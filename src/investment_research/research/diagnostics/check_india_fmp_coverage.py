"""
Check Financial Modeling Prep coverage for Indian equities.

This script is a lightweight probe for deciding whether FMP can be used later
as a live-data provider or fallback source. The official long-history India
LambdaMART price spine should still come from NSE/BSE bhavcopy plus corporate
actions; this checker only measures FMP symbol, recent price, profile, and
fundamental-statement availability.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from investment_research.data.fundamental.datasetBuilder import (
    _dedupe_tickers,
    load_india_universe_metadata,
)


FMP_ENV_VARS = ("FMP_API_KEY", "FINANCIAL_MODELING_PREP_API_KEY")
FMP_BASE_URL = "https://financialmodelingprep.com/api/v3"
FMP_DEFAULT_CACHE_DIR = ".cache/fmp"
FMP_DEFAULT_REQUESTS_PER_MINUTE = 120
FMP_SEARCH_EXCHANGES = ("NSE", "BSE")
FMP_SUFFIX_CANDIDATES = (".NS", ".BO", ".NSE", ".BSE")


def _load_fmp_api_key(env_file: str | None = ".env") -> Optional[str]:
    """Load an FMP key from environment or a simple dotenv-style file."""
    for env_name in FMP_ENV_VARS:
        value = os.getenv(env_name)
        if value:
            return value.strip().strip('"').strip("'")

    if not env_file:
        return None
    env_path = Path(env_file).expanduser().resolve()
    if not env_path.exists():
        return None

    try:
        with env_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                key, value = stripped.split("=", 1)
                if key.strip() in FMP_ENV_VARS:
                    return value.strip().strip('"').strip("'")
    except OSError:
        return None
    return None


def _project_root_symbol(ticker: str, metadata: dict | None = None) -> str:
    metadata = metadata or {}
    symbol = str(metadata.get("nse_symbol") or ticker or "").strip().upper()
    for suffix in (".NS", ".NSE", ".BO", ".BSE"):
        if symbol.endswith(suffix):
            symbol = symbol[: -len(suffix)]
    return symbol


def _company_tokens(company_name: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[A-Z0-9]+", str(company_name or "").upper())
        if len(token) >= 4 and token not in {"LTD", "LIMITED", "INDIA", "PRIVATE"}
    }


def _fmp_symbol_candidates(ticker: str, metadata: dict | None = None) -> list[str]:
    """Return likely FMP symbols before using the search endpoint."""
    root = _project_root_symbol(ticker, metadata)
    if not root:
        return []
    candidates = [ticker.upper()] if "." in str(ticker) else []
    candidates.extend(f"{root}{suffix}" for suffix in FMP_SUFFIX_CANDIDATES)
    candidates.append(root)
    return list(dict.fromkeys(candidate for candidate in candidates if candidate))


def _score_fmp_symbol_match(project_ticker: str, match: dict, metadata: dict | None = None) -> float:
    """Score an FMP search/profile match for an Indian equity ticker."""
    metadata = metadata or {}
    root = _project_root_symbol(project_ticker, metadata)
    symbol = str(match.get("symbol") or match.get("Symbol") or "").strip().upper()
    name = str(match.get("name") or match.get("companyName") or "").strip().upper()
    exchange = str(
        match.get("exchangeShortName")
        or match.get("exchange")
        or match.get("stockExchange")
        or ""
    ).strip().upper()
    currency = str(match.get("currency") or match.get("reportedCurrency") or "").strip().upper()
    match_type = str(match.get("type") or "").strip().upper()
    symbol_root = symbol.split(".")[0]

    score = 0.0
    if symbol_root == root:
        score += 100.0
    elif symbol_root.startswith(root) or root.startswith(symbol_root):
        score += 35.0
    if symbol.endswith(FMP_SUFFIX_CANDIDATES):
        score += 30.0
    if exchange in {"NSE", "BSE", "NATIONAL STOCK EXCHANGE OF INDIA", "BOMBAY STOCK EXCHANGE"}:
        score += 45.0
    if "INDIA" in exchange:
        score += 20.0
    if currency == "INR":
        score += 35.0
    if match_type in {"STOCK", "EQUITY"}:
        score += 10.0

    tokens = _company_tokens(metadata.get("company_name", ""))
    if tokens:
        score += min(sum(1 for token in tokens if token in name) * 8.0, 24.0)

    if currency and currency != "INR":
        score -= 25.0
    if exchange in {"NASDAQ", "NYSE", "AMEX"}:
        score -= 30.0
    return score


def _fmp_message(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("Error Message", "error", "message", "Message", "Information"):
            value = payload.get(key)
            if value:
                return str(value)
    return ""


def _fmp_report_count(payload: Any) -> int:
    return len(payload) if isinstance(payload, list) else 0


def _fmp_date_bounds(payload: Any, date_key: str) -> tuple[str, str, int]:
    if not isinstance(payload, list) or not payload:
        return "", "", 0
    dates = pd.to_datetime(
        [item.get(date_key) for item in payload if isinstance(item, dict)],
        errors="coerce",
    ).dropna()
    if len(dates) == 0:
        return "", "", 0
    return dates.min().date().isoformat(), dates.max().date().isoformat(), int(len(dates))


def _historical_price_rows(payload: Any) -> tuple[str, str, int]:
    if not isinstance(payload, dict):
        return "", "", 0
    history = payload.get("historical")
    if not isinstance(history, list) or not history:
        return "", "", 0
    return _fmp_date_bounds(history, "date")


class FMPClient:
    """Small cached FMP client for India provider coverage probes."""

    def __init__(
        self,
        api_key: str,
        cache_dir: str = FMP_DEFAULT_CACHE_DIR,
        max_requests_per_minute: int | None = FMP_DEFAULT_REQUESTS_PER_MINUTE,
    ):
        if not api_key:
            raise ValueError(
                f"FMP API key is required. Pass --fmp-api-key or set one of {', '.join(FMP_ENV_VARS)}."
            )
        self.api_key = api_key
        self.cache_dir = Path(cache_dir).expanduser().resolve()
        self.max_requests_per_minute = max_requests_per_minute
        self._request_lock = threading.Lock()
        self._request_timestamps: list[float] = []
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _throttle_if_needed(self) -> None:
        if not self.max_requests_per_minute or self.max_requests_per_minute <= 0:
            return
        with self._request_lock:
            now = time.monotonic()
            window_start = now - 60.0
            self._request_timestamps = [ts for ts in self._request_timestamps if ts >= window_start]
            if len(self._request_timestamps) >= self.max_requests_per_minute:
                sleep_for = 60.0 - (now - self._request_timestamps[0]) + 0.05
                if sleep_for > 0:
                    time.sleep(sleep_for)
                now = time.monotonic()
                window_start = now - 60.0
                self._request_timestamps = [ts for ts in self._request_timestamps if ts >= window_start]
            self._request_timestamps.append(time.monotonic())

    def _cache_path(self, endpoint: str, params: dict[str, Any]) -> Path:
        key = endpoint + "_" + "_".join(f"{k}-{v}" for k, v in sorted(params.items()) if k != "apikey")
        safe_key = re.sub(r"[^A-Za-z0-9_.-]+", "_", key).strip("_") or "fmp"
        return self.cache_dir / f"{safe_key[:220]}.json"

    def get_json(self, endpoint: str, **params: Any) -> Any:
        endpoint = endpoint.strip("/")
        query = {key: value for key, value in params.items() if value is not None}
        cache_path = self._cache_path(endpoint, query)
        if cache_path.exists():
            try:
                with cache_path.open("r", encoding="utf-8") as fh:
                    return json.load(fh)
            except (OSError, json.JSONDecodeError):
                pass

        query["apikey"] = self.api_key
        url = f"{FMP_BASE_URL}/{endpoint}?{urllib.parse.urlencode(query)}"
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        self._throttle_if_needed()
        with urllib.request.urlopen(request, timeout=45) as response:
            payload = json.loads(response.read().decode("utf-8"))
        with cache_path.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, default=str)
        return payload

    def search_symbol_with_message(
        self,
        ticker: str,
        metadata: dict | None = None,
        limit: int = 10,
    ) -> tuple[Optional[dict], str]:
        metadata = metadata or {}
        root = _project_root_symbol(ticker, metadata)
        terms = [root, metadata.get("company_name", ""), metadata.get("isin", "")]
        matches: list[dict] = []
        messages = []
        for term in list(dict.fromkeys(str(term).strip() for term in terms if str(term).strip())):
            for exchange in FMP_SEARCH_EXCHANGES:
                payload = self.get_json("search", query=term, limit=limit, exchange=exchange)
                if isinstance(payload, list):
                    matches.extend(item for item in payload if isinstance(item, dict))
                else:
                    message = _fmp_message(payload)
                    if message:
                        messages.append(f"search {term}/{exchange}: {message}")
        if not matches:
            return None, " | ".join(messages) or "search returned no list matches"
        ranked = sorted(
            matches,
            key=lambda match: _score_fmp_symbol_match(ticker, match, metadata),
            reverse=True,
        )
        best = ranked[0]
        if _score_fmp_symbol_match(ticker, best, metadata) <= 0:
            return None, "search matches did not score as India equity candidates"
        return best, " | ".join(messages)

    def search_symbol(self, ticker: str, metadata: dict | None = None, limit: int = 10) -> Optional[dict]:
        match, _ = self.search_symbol_with_message(ticker, metadata=metadata, limit=limit)
        return match

    def resolve_symbol(
        self,
        ticker: str,
        metadata: dict | None = None,
        skip_search: bool = False,
    ) -> tuple[str, dict, str]:
        metadata = metadata or {}
        messages = []
        for candidate in _fmp_symbol_candidates(ticker, metadata):
            profile_payload = self.get_json(f"profile/{candidate}")
            message = _fmp_message(profile_payload)
            if message:
                messages.append(f"profile {candidate}: {message}")
            profile = profile_payload if isinstance(profile_payload, list) else []
            if profile:
                return candidate, profile[0], " | ".join(messages)
        if skip_search:
            return "", {}, " | ".join(messages) or "direct symbol candidates returned no profiles"
        match, search_message = self.search_symbol_with_message(ticker, metadata=metadata)
        if search_message:
            messages.append(search_message)
        if not match:
            return "", {}, " | ".join(messages) or "No FMP symbol resolved"
        symbol = str(match.get("symbol") or "").strip()
        profile_payload = self.get_json(f"profile/{symbol}")
        message = _fmp_message(profile_payload)
        if message:
            messages.append(f"profile {symbol}: {message}")
        profile = profile_payload if isinstance(profile_payload, list) else []
        return symbol, (profile[0] if profile else {}), " | ".join(messages)

    def get_profile(self, symbol: str) -> list[dict]:
        payload = self.get_json(f"profile/{symbol}")
        return payload if isinstance(payload, list) else []

    def get_historical_prices(self, symbol: str, start: str, end: str) -> Any:
        return self.get_json(f"historical-price-full/{symbol}", **{"from": start, "to": end})

    def get_income_statement(self, symbol: str, limit: int) -> Any:
        return self.get_json(f"income-statement/{symbol}", period="annual", limit=limit)

    def get_balance_sheet(self, symbol: str, limit: int) -> Any:
        return self.get_json(f"balance-sheet-statement/{symbol}", period="annual", limit=limit)

    def get_cash_flow(self, symbol: str, limit: int) -> Any:
        return self.get_json(f"cash-flow-statement/{symbol}", period="annual", limit=limit)

    def get_key_metrics(self, symbol: str, limit: int) -> Any:
        return self.get_json(f"key-metrics/{symbol}", period="annual", limit=limit)

    def get_ratios(self, symbol: str, limit: int) -> Any:
        return self.get_json(f"ratios/{symbol}", period="annual", limit=limit)

    def get_stock_list(self) -> Any:
        return self.get_json("stock/list")


def _recommend(row: dict) -> str:
    if row.get("fmp_has_prices") and row.get("fmp_has_fundamentals"):
        return "fmp_full_fallback_candidate"
    if row.get("fmp_profile_ok") and row.get("fmp_has_prices"):
        return "fmp_live_price_candidate"
    if row.get("fmp_has_fundamentals"):
        return "fmp_fundamentals_candidate"
    if row.get("fmp_symbol_found"):
        return "fmp_symbol_only"
    return "missing_or_unusable"


def _check_fmp_ticker(
    ticker: str,
    metadata: dict,
    client: FMPClient,
    start: str,
    end: str,
    statement_limit: int,
    skip_prices: bool,
    skip_fundamentals: bool,
    skip_symbol_search: bool,
) -> dict:
    result = {
        "fmp_symbol": "",
        "fmp_symbol_found": False,
        "fmp_profile_ok": False,
        "fmp_exchange": "",
        "fmp_currency": "",
        "fmp_price_rows": 0,
        "fmp_price_first_date": "",
        "fmp_price_last_date": "",
        "fmp_has_prices": False,
        "fmp_income_reports": 0,
        "fmp_balance_reports": 0,
        "fmp_cash_reports": 0,
        "fmp_key_metric_reports": 0,
        "fmp_ratio_reports": 0,
        "fmp_first_fiscal_date": "",
        "fmp_last_fiscal_date": "",
        "fmp_filing_date_rows": 0,
        "fmp_has_filing_dates": False,
        "fmp_has_fundamentals": False,
        "fmp_message": "",
        "fmp_error": "",
        "fmp_candidate_symbols": "",
    }
    try:
        candidates = _fmp_symbol_candidates(ticker, metadata)
        symbol, profile, resolver_message = client.resolve_symbol(
            ticker,
            metadata=metadata,
            skip_search=skip_symbol_search,
        )
        result["fmp_candidate_symbols"] = ",".join(candidates)
        result["fmp_symbol"] = symbol
        result["fmp_symbol_found"] = bool(symbol)
        if not symbol:
            result["fmp_message"] = resolver_message or "No FMP symbol resolved"
            return result

        result.update(
            {
                "fmp_profile_ok": bool(profile),
                "fmp_exchange": str(
                    profile.get("exchangeShortName")
                    or profile.get("exchange")
                    or profile.get("stockExchange")
                    or ""
                ),
                "fmp_currency": str(profile.get("currency") or profile.get("reportedCurrency") or ""),
            }
        )

        messages = []
        if not skip_prices:
            prices = client.get_historical_prices(symbol, start=start, end=end)
            first_date, last_date, rows = _historical_price_rows(prices)
            messages.append(_fmp_message(prices))
            result.update(
                {
                    "fmp_price_rows": rows,
                    "fmp_price_first_date": first_date,
                    "fmp_price_last_date": last_date,
                    "fmp_has_prices": rows > 0,
                }
            )

        if not skip_fundamentals:
            income = client.get_income_statement(symbol, limit=statement_limit)
            balance = client.get_balance_sheet(symbol, limit=statement_limit)
            cash = client.get_cash_flow(symbol, limit=statement_limit)
            metrics = client.get_key_metrics(symbol, limit=statement_limit)
            ratios = client.get_ratios(symbol, limit=statement_limit)
            messages.extend(_fmp_message(payload) for payload in (income, balance, cash, metrics, ratios))

            first_fiscal, last_fiscal, fiscal_rows = _fmp_date_bounds(income, "date")
            _, _, filling_rows = _fmp_date_bounds(income, "fillingDate")
            result.update(
                {
                    "fmp_income_reports": _fmp_report_count(income),
                    "fmp_balance_reports": _fmp_report_count(balance),
                    "fmp_cash_reports": _fmp_report_count(cash),
                    "fmp_key_metric_reports": _fmp_report_count(metrics),
                    "fmp_ratio_reports": _fmp_report_count(ratios),
                    "fmp_first_fiscal_date": first_fiscal,
                    "fmp_last_fiscal_date": last_fiscal,
                    "fmp_filing_date_rows": filling_rows,
                    "fmp_has_filing_dates": filling_rows > 0,
                    "fmp_has_fundamentals": (
                        fiscal_rows > 0
                        and _fmp_report_count(balance) > 0
                        and _fmp_report_count(cash) > 0
                    ),
                }
            )
        result["fmp_message"] = " | ".join(message for message in messages if message)[:500]
        if resolver_message and not result["fmp_message"]:
            result["fmp_message"] = resolver_message[:500]
    except Exception as exc:
        result["fmp_error"] = str(exc)
    return result


def _top_text_counts(frame: pd.DataFrame, column: str, limit: int = 10) -> dict:
    if column not in frame.columns:
        return {}
    values = frame[column].fillna("").astype(str).str.strip()
    values = values[values.ne("")]
    if values.empty:
        return {}
    return values.value_counts().head(limit).to_dict()


def _summarize_exchange_stock_list(payload: Any) -> dict:
    summary = {
        "available": isinstance(payload, list),
        "total_symbols": len(payload) if isinstance(payload, list) else 0,
        "exchange_counts": {},
        "nse_sample_symbols": [],
        "bse_sample_symbols": [],
        "message": _fmp_message(payload),
    }
    if not isinstance(payload, list):
        return summary

    frame = pd.DataFrame([item for item in payload if isinstance(item, dict)])
    if frame.empty:
        return summary
    exchange_col = None
    for candidate in ("exchangeShortName", "exchange", "stockExchange"):
        if candidate in frame.columns:
            exchange_col = candidate
            break
    if not exchange_col:
        return summary

    exchanges = frame[exchange_col].fillna("").astype(str).str.upper()
    summary["exchange_counts"] = exchanges.value_counts().head(25).to_dict()
    if "symbol" in frame.columns:
        symbols = frame["symbol"].fillna("").astype(str)
        summary["nse_sample_symbols"] = symbols[exchanges.eq("NSE")].head(20).tolist()
        summary["bse_sample_symbols"] = symbols[exchanges.eq("BSE")].head(20).tolist()
    return summary


def _build_summary(frame: pd.DataFrame, start: str, end: str) -> dict:
    checked = int(len(frame))
    full_count = 0
    if {"fmp_has_prices", "fmp_has_fundamentals"}.issubset(frame.columns):
        full_count = int((frame["fmp_has_prices"].astype(bool) & frame["fmp_has_fundamentals"].astype(bool)).sum())
    summary = {
        "checked_tickers": checked,
        "fmp_symbol_found": int(frame["fmp_symbol_found"].sum()) if "fmp_symbol_found" in frame else 0,
        "fmp_profile_ok": int(frame["fmp_profile_ok"].sum()) if "fmp_profile_ok" in frame else 0,
        "fmp_has_prices": int(frame["fmp_has_prices"].sum()) if "fmp_has_prices" in frame else 0,
        "fmp_has_fundamentals": int(frame["fmp_has_fundamentals"].sum()) if "fmp_has_fundamentals" in frame else 0,
        "fmp_has_filing_dates": int(frame["fmp_has_filing_dates"].sum()) if "fmp_has_filing_dates" in frame else 0,
        "fmp_has_prices_and_fundamentals": full_count,
        "recommendation_counts": frame["recommendation"].value_counts().to_dict() if "recommendation" in frame else {},
        "top_fmp_messages": _top_text_counts(frame, "fmp_message"),
        "top_fmp_errors": _top_text_counts(frame, "fmp_error"),
        "price_window": {"start": start, "end": end},
    }
    denominator = max(1, checked)
    symbol_pct = summary["fmp_symbol_found"] / denominator
    fundamentals_pct = summary["fmp_has_fundamentals"] / denominator
    if symbol_pct >= 0.90 and fundamentals_pct >= 0.70:
        verdict = "candidate_for_fundamental_fallback"
    elif symbol_pct >= 0.70 and summary["fmp_has_prices"] / denominator >= 0.70:
        verdict = "candidate_for_live_price_fallback"
    else:
        verdict = "insufficient_coverage_in_sample"
    summary["coverage_pct"] = {
        "symbol_found": round(symbol_pct * 100, 1),
        "prices": round((summary["fmp_has_prices"] / denominator) * 100, 1),
        "fundamentals": round(fundamentals_pct * 100, 1),
        "filing_dates": round((summary["fmp_has_filing_dates"] / denominator) * 100, 1),
        "full_price_and_fundamental": round((full_count / denominator) * 100, 1),
    }
    summary["verdict"] = verdict
    return summary


def run_coverage_check(args: argparse.Namespace) -> tuple[pd.DataFrame, dict]:
    if args.tickers:
        requested = [ticker.strip() for ticker in args.tickers.split(",") if ticker.strip()]
        tickers = [ticker if "." in ticker else f"{ticker}.NS" for ticker in requested]
        metadata: dict[str, dict] = {}
    else:
        tickers, metadata = load_india_universe_metadata(
            universe_csv=args.india_universe_csv,
            universe_url=args.india_universe_url,
            target_size=args.india_universe_size,
            index_name="NIFTY 500",
        )
    tickers = _dedupe_tickers(tickers)
    if args.limit:
        tickers = tickers[: args.limit]

    api_key = args.fmp_api_key or _load_fmp_api_key(args.env_file)
    if not api_key:
        raise ValueError(
            f"FMP API key not found. Set {FMP_ENV_VARS[0]} in the environment/.env or pass --fmp-api-key."
        )
    client = FMPClient(
        api_key=api_key,
        cache_dir=args.fmp_cache_dir,
        max_requests_per_minute=args.fmp_requests_per_minute,
    )
    exchange_stock_list_summary = None
    if args.probe_exchange_list:
        exchange_stock_list_summary = _summarize_exchange_stock_list(client.get_stock_list())

    end = args.end or datetime.now().date().isoformat()
    start = args.start or (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=args.price_days)).date().isoformat()

    def check_one(ticker: str) -> dict:
        meta = metadata.get(ticker, {})
        row = {
            "ticker": ticker,
            "nse_symbol": meta.get("nse_symbol", ticker.replace(".NS", "")),
            "company_name": meta.get("company_name", ""),
            "isin": meta.get("isin", ""),
            "sector": meta.get("sector", ""),
            "industry": meta.get("industry", ""),
        }
        row.update(
            _check_fmp_ticker(
                ticker=ticker,
                metadata=meta,
                client=client,
                start=start,
                end=end,
                statement_limit=args.statement_limit,
                skip_prices=args.skip_prices,
                skip_fundamentals=args.skip_fundamentals,
                skip_symbol_search=args.skip_symbol_search,
            )
        )
        row["recommendation"] = _recommend(row)
        return row

    rows = []
    workers = max(1, int(args.workers or 1))
    if workers == 1:
        for idx, ticker in enumerate(tickers, start=1):
            rows.append(check_one(ticker))
            print(f"[{idx}/{len(tickers)}] {ticker}")
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(check_one, ticker): ticker for ticker in tickers}
            for idx, future in enumerate(as_completed(futures), start=1):
                rows.append(future.result())
                print(f"[{idx}/{len(tickers)}] {futures[future]}")

    frame = pd.DataFrame(rows).sort_values("ticker").reset_index(drop=True)
    summary = _build_summary(frame, start=start, end=end)
    if exchange_stock_list_summary is not None:
        summary["fmp_stock_list_probe"] = exchange_stock_list_summary
    return frame, summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check FMP coverage for Indian equities as a live/fallback provider."
    )
    parser.add_argument("--tickers", default=None, help="Comma-separated ticker override, e.g. RELIANCE.NS,TCS.NS")
    parser.add_argument("--limit", type=int, default=25, help="Limit universe size for a quick check; use 500 for full Nifty 500")
    parser.add_argument("--workers", type=int, default=2, help="Concurrent FMP checks")
    parser.add_argument("--output-dir", default="./india_fmp_coverage", help="Directory for CSV/JSON report")
    parser.add_argument("--start", default=None, help="Price check start date. Defaults to --price-days before --end")
    parser.add_argument("--end", default=None, help="Price check end date. Defaults to today")
    parser.add_argument("--price-days", type=int, default=365, help="Recent price history window when --start is omitted")
    parser.add_argument("--statement-limit", type=int, default=80, help="Annual statement rows requested per endpoint")
    parser.add_argument("--india-universe-csv", default=None, help="Local NSE-style constituent CSV")
    parser.add_argument("--india-universe-url", default=None, help="NSE-style constituent CSV URL")
    parser.add_argument("--india-universe-size", type=int, default=500, help="India universe size to load")
    parser.add_argument("--env-file", default=".env", help="Optional .env file containing FMP_API_KEY")
    parser.add_argument("--fmp-api-key", default=None, help="FMP API key. Defaults to FMP_API_KEY from environment/.env")
    parser.add_argument("--fmp-cache-dir", default=FMP_DEFAULT_CACHE_DIR, help="Local cache directory for FMP responses")
    parser.add_argument(
        "--fmp-requests-per-minute",
        type=int,
        default=FMP_DEFAULT_REQUESTS_PER_MINUTE,
        help="Shared FMP rate limit across workers; set 0 to disable",
    )
    parser.add_argument("--skip-symbol-search", action="store_true", help="Only try direct .NS/.BO/.NSE/.BSE symbol candidates")
    parser.add_argument("--skip-prices", action="store_true", help="Skip FMP historical price endpoint checks")
    parser.add_argument("--skip-fundamentals", action="store_true", help="Skip FMP statement/key-metric/ratio endpoint checks")
    parser.add_argument(
        "--probe-exchange-list",
        action="store_true",
        help="Also call FMP stock/list once and summarize whether NSE/BSE symbols are exposed",
    )
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    os.makedirs(args.output_dir, exist_ok=True)
    frame, summary = run_coverage_check(args)

    csv_path = os.path.join(args.output_dir, "india_fmp_coverage.csv")
    json_path = os.path.join(args.output_dir, "india_fmp_coverage_summary.json")
    frame.to_csv(csv_path, index=False)
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, default=str)

    print("\nFMP coverage summary")
    print(json.dumps(summary, indent=2, default=str))
    print(f"\nSaved CSV: {csv_path}")
    print(f"Saved summary: {json_path}")


if __name__ == "__main__":
    main()
