"""
Check US equity and forex data availability across Alpha Vantage and yfinance.

Examples:
  python -m investment_research.research.diagnostics.check_us_forex_provider_coverage --asset-class us --limit 50
  python -m investment_research.research.diagnostics.check_us_forex_provider_coverage --asset-class forex --tickers EUR/USD,USD/INR
"""

import argparse
import json
import os
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd
import yfinance as yf

from investment_research.data.fundamental.datasetBuilder import (
    ALPHA_VANTAGE_BASE_URL,
    ALPHA_VANTAGE_DEFAULT_CACHE_DIR,
    ALPHA_VANTAGE_DEFAULT_REQUESTS_PER_MINUTE,
    AlphaVantageClient,
    US_TICKERS,
    _dedupe_tickers,
    _load_alpha_vantage_symbol_map,
    _load_env_api_key,
)


DEFAULT_FOREX_PAIRS = [
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "USD/CHF",
    "AUD/USD",
    "USD/CAD",
    "NZD/USD",
    "USD/INR",
    "EUR/INR",
    "GBP/INR",
    "JPY/INR",
]


def _safe_int(value) -> int:
    try:
        return int(value)
    except Exception:
        return 0


def _series_bounds(series: pd.Series) -> tuple[str, str, int]:
    values = series.dropna().sort_index()
    if values.empty:
        return "", "", 0
    return values.index.min().date().isoformat(), values.index.max().date().isoformat(), int(values.shape[0])


def _alpha_message(payload: dict) -> str:
    return AlphaVantageClient._alpha_vantage_message(payload) or ""


def _alpha_report_count(payload: dict) -> int:
    reports = payload.get("annualReports", [])
    return len(reports) if isinstance(reports, list) else 0


def _safe_cache_key(*parts: str) -> str:
    joined = "_".join(str(part) for part in parts if part)
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", joined).strip("_") or "payload"


def _read_or_fetch_json(cache_dir: str, cache_key: str, params: dict) -> dict:
    os.makedirs(cache_dir, exist_ok=True)
    cache_path = os.path.join(cache_dir, f"{cache_key}.json")
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            return payload if isinstance(payload, dict) else {}
        except (OSError, json.JSONDecodeError):
            pass

    url = f"{ALPHA_VANTAGE_BASE_URL}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=45) as response:
        payload = json.loads(response.read().decode("utf-8"))
    with open(cache_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    return payload if isinstance(payload, dict) else {}


def _parse_fx_pair(pair: str) -> tuple[str, str]:
    clean = pair.strip().upper().replace("-", "/")
    if "/" in clean:
        left, right = clean.split("/", 1)
        return left.strip(), right.strip()
    if len(clean) == 6:
        return clean[:3], clean[3:]
    raise ValueError(f"Invalid forex pair: {pair}. Use EUR/USD or EURUSD.")


def _pair_to_yfinance(pair: str) -> str:
    left, right = _parse_fx_pair(pair)
    return f"{left}{right}=X"


def _alpha_fx_daily(
    pair: str,
    api_key: Optional[str],
    cache_dir: str,
) -> tuple[pd.Series, str, str]:
    if not api_key:
        return pd.Series(dtype=float), "", "Alpha Vantage API key not configured"
    left, right = _parse_fx_pair(pair)
    payload = _read_or_fetch_json(
        cache_dir=cache_dir,
        cache_key=_safe_cache_key("FX_DAILY", left, right),
        params={
            "function": "FX_DAILY",
            "from_symbol": left,
            "to_symbol": right,
            "outputsize": "full",
            "apikey": api_key,
        },
    )
    message = _alpha_message(payload)
    time_series = payload.get("Time Series FX (Daily)", {})
    if not isinstance(time_series, dict) or not time_series:
        return pd.Series(dtype=float), message, ""

    values = {}
    for date_str, row in time_series.items():
        if not isinstance(row, dict):
            continue
        close = pd.to_numeric(row.get("4. close"), errors="coerce")
        if pd.notna(close):
            values[pd.Timestamp(date_str)] = float(close)
    series = pd.Series(values, name=pair).sort_index()
    return series, message, ""


def _check_yfinance_prices(symbol: str, start: str, end: str) -> dict:
    result = {
        "yf_price_rows": 0,
        "yf_price_first_date": "",
        "yf_price_last_date": "",
        "yf_has_prices": False,
        "yf_error": "",
    }
    try:
        raw = yf.download(symbol, start=start, end=end, auto_adjust=True, progress=False, threads=False)
        if raw is not None and not raw.empty:
            close = raw["Close"] if "Close" in raw.columns else pd.Series(dtype=float)
            first_date, last_date, rows = _series_bounds(close)
            result.update(
                {
                    "yf_price_rows": rows,
                    "yf_price_first_date": first_date,
                    "yf_price_last_date": last_date,
                    "yf_has_prices": rows > 0,
                }
            )
    except Exception as exc:
        result["yf_error"] = str(exc)
    return result


def _check_yfinance_fundamentals(ticker: str) -> dict:
    result = {
        "yf_financial_cols": 0,
        "yf_balance_cols": 0,
        "yf_cashflow_cols": 0,
        "yf_has_fundamentals": False,
        "yf_fundamental_error": "",
    }
    try:
        stock = yf.Ticker(ticker)
        financial_cols = _safe_int(getattr(stock, "financials", pd.DataFrame()).shape[1])
        balance_cols = _safe_int(getattr(stock, "balance_sheet", pd.DataFrame()).shape[1])
        cashflow_cols = _safe_int(getattr(stock, "cashflow", pd.DataFrame()).shape[1])
        result.update(
            {
                "yf_financial_cols": financial_cols,
                "yf_balance_cols": balance_cols,
                "yf_cashflow_cols": cashflow_cols,
                "yf_has_fundamentals": financial_cols > 0 and balance_cols > 0 and cashflow_cols > 0,
            }
        )
    except Exception as exc:
        result["yf_fundamental_error"] = str(exc)
    return result


def _check_us_equity(
    ticker: str,
    start: str,
    end: str,
    client: Optional[AlphaVantageClient],
    skip_alpha: bool,
    skip_yfinance: bool,
) -> dict:
    row = {
        "asset_class": "us",
        "ticker": ticker,
        "provider_symbol": ticker,
        "alpha_price_rows": 0,
        "alpha_price_first_date": "",
        "alpha_price_last_date": "",
        "alpha_has_prices": False,
        "alpha_overview_ok": False,
        "alpha_income_reports": 0,
        "alpha_balance_reports": 0,
        "alpha_cash_reports": 0,
        "alpha_has_fundamentals": False,
        "alpha_message": "",
        "alpha_error": "",
    }
    if not skip_alpha and client is not None:
        try:
            series = client.get_daily_adjusted_close(ticker)
            first_date, last_date, rows = _series_bounds(series)
            overview = client.get_json("OVERVIEW", ticker)
            income = client.get_json("INCOME_STATEMENT", ticker)
            balance = client.get_json("BALANCE_SHEET", ticker)
            cash = client.get_json("CASH_FLOW", ticker)
            messages = [
                _alpha_message(payload)
                for payload in (overview, income, balance, cash)
                if _alpha_message(payload)
            ]
            income_reports = _alpha_report_count(income)
            balance_reports = _alpha_report_count(balance)
            cash_reports = _alpha_report_count(cash)
            row.update(
                {
                    "alpha_price_rows": rows,
                    "alpha_price_first_date": first_date,
                    "alpha_price_last_date": last_date,
                    "alpha_has_prices": rows > 0,
                    "alpha_overview_ok": bool(overview.get("Symbol") or overview.get("Name")),
                    "alpha_income_reports": income_reports,
                    "alpha_balance_reports": balance_reports,
                    "alpha_cash_reports": cash_reports,
                    "alpha_has_fundamentals": income_reports > 0 and balance_reports > 0 and cash_reports > 0,
                    "alpha_message": " | ".join(messages[:3]),
                }
            )
        except Exception as exc:
            row["alpha_error"] = str(exc)

    if skip_yfinance:
        row.update(
            {
                "yf_price_rows": 0,
                "yf_price_first_date": "",
                "yf_price_last_date": "",
                "yf_has_prices": False,
                "yf_error": "Skipped",
                "yf_financial_cols": 0,
                "yf_balance_cols": 0,
                "yf_cashflow_cols": 0,
                "yf_has_fundamentals": False,
                "yf_fundamental_error": "Skipped",
            }
        )
    else:
        row.update(_check_yfinance_prices(ticker, start, end))
        row.update(_check_yfinance_fundamentals(ticker))
    row["recommendation"] = _recommend(row, asset_class="us")
    return row


def _check_forex_pair(
    pair: str,
    start: str,
    end: str,
    api_key: Optional[str],
    alpha_cache_dir: str,
    skip_alpha: bool,
    skip_yfinance: bool,
) -> dict:
    yf_symbol = _pair_to_yfinance(pair)
    row = {
        "asset_class": "forex",
        "ticker": pair.upper(),
        "provider_symbol": yf_symbol,
        "alpha_price_rows": 0,
        "alpha_price_first_date": "",
        "alpha_price_last_date": "",
        "alpha_has_prices": False,
        "alpha_overview_ok": False,
        "alpha_income_reports": 0,
        "alpha_balance_reports": 0,
        "alpha_cash_reports": 0,
        "alpha_has_fundamentals": False,
        "alpha_message": "",
        "alpha_error": "",
        "yf_financial_cols": 0,
        "yf_balance_cols": 0,
        "yf_cashflow_cols": 0,
        "yf_has_fundamentals": False,
        "yf_fundamental_error": "Not applicable",
    }
    if not skip_alpha:
        try:
            series, message, error = _alpha_fx_daily(pair, api_key=api_key, cache_dir=alpha_cache_dir)
            series = series[(series.index >= pd.Timestamp(start)) & (series.index <= pd.Timestamp(end))]
            first_date, last_date, rows = _series_bounds(series)
            row.update(
                {
                    "alpha_price_rows": rows,
                    "alpha_price_first_date": first_date,
                    "alpha_price_last_date": last_date,
                    "alpha_has_prices": rows > 0,
                    "alpha_message": message,
                    "alpha_error": error,
                }
            )
        except Exception as exc:
            row["alpha_error"] = str(exc)

    if skip_yfinance:
        row.update(
            {
                "yf_price_rows": 0,
                "yf_price_first_date": "",
                "yf_price_last_date": "",
                "yf_has_prices": False,
                "yf_error": "Skipped",
            }
        )
    else:
        row.update(_check_yfinance_prices(yf_symbol, start, end))
    row["recommendation"] = _recommend(row, asset_class="forex")
    return row


def _recommend(row: dict, asset_class: str) -> str:
    if asset_class == "forex":
        if row["alpha_has_prices"] and row["yf_has_prices"]:
            return "alpha_and_yfinance_prices"
        if row["alpha_has_prices"]:
            return "alpha_prices"
        if row["yf_has_prices"]:
            return "yfinance_prices"
        return "missing_or_unusable"

    if row["alpha_has_prices"] and row["alpha_has_fundamentals"]:
        return "alpha_vantage_full"
    if row["yf_has_prices"] and row["yf_has_fundamentals"]:
        return "yfinance_full"
    if row["yf_has_prices"] and row["alpha_has_fundamentals"]:
        return "yfinance_prices_alpha_fundamentals"
    if row["yf_has_prices"]:
        return "yfinance_prices_only"
    if row["alpha_has_prices"]:
        return "alpha_prices_only"
    return "missing_or_unusable"


def _build_alpha_client(args, api_key: Optional[str]) -> Optional[AlphaVantageClient]:
    if args.skip_alpha_vantage or not api_key:
        return None
    symbol_map = _load_alpha_vantage_symbol_map(args.alpha_vantage_symbol_map)
    return AlphaVantageClient(
        api_key=api_key,
        cache_dir=args.alpha_vantage_cache_dir,
        symbol_map=symbol_map,
        max_requests_per_minute=args.alpha_vantage_requests_per_minute,
        auto_resolve_symbols=False,
    )


def _selected_tickers(args) -> list[str]:
    if args.tickers:
        return [item.strip().upper() for item in args.tickers.split(",") if item.strip()]
    if args.asset_class == "forex":
        tickers = DEFAULT_FOREX_PAIRS
    else:
        tickers = US_TICKERS
    tickers = _dedupe_tickers(tickers)
    return tickers[: args.limit] if args.limit else tickers


def run_coverage_check(args) -> tuple[pd.DataFrame, dict]:
    api_key = args.alpha_vantage_api_key or _load_env_api_key(args.env_file)
    client = _build_alpha_client(args, api_key)
    end = args.end or datetime.now().date().isoformat()
    start = args.start or (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=args.price_days)).date().isoformat()
    tickers = _selected_tickers(args)

    def check_one(ticker: str) -> dict:
        if args.asset_class == "forex":
            return _check_forex_pair(
                ticker,
                start=start,
                end=end,
                api_key=api_key,
                alpha_cache_dir=args.alpha_vantage_cache_dir,
                skip_alpha=args.skip_alpha_vantage,
                skip_yfinance=args.skip_yfinance,
            )
        return _check_us_equity(
            ticker,
            start=start,
            end=end,
            client=client,
            skip_alpha=args.skip_alpha_vantage,
            skip_yfinance=args.skip_yfinance,
        )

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
    summary = {
        "asset_class": args.asset_class,
        "checked_tickers": int(len(frame)),
        "alpha_has_prices": int(frame["alpha_has_prices"].sum()) if "alpha_has_prices" in frame else 0,
        "alpha_has_fundamentals": int(frame["alpha_has_fundamentals"].sum()) if "alpha_has_fundamentals" in frame else 0,
        "yf_has_prices": int(frame["yf_has_prices"].sum()) if "yf_has_prices" in frame else 0,
        "yf_has_fundamentals": int(frame["yf_has_fundamentals"].sum()) if "yf_has_fundamentals" in frame else 0,
        "recommendation_counts": frame["recommendation"].value_counts().to_dict(),
        "price_window": {"start": start, "end": end},
    }
    return frame, summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check US equity or forex data availability in Alpha Vantage and yfinance."
    )
    parser.add_argument("--asset-class", choices=["us", "forex"], default="us", help="Instrument universe to check")
    parser.add_argument("--tickers", default=None, help="Comma-separated override, e.g. AAPL,MSFT or EUR/USD,USD/INR")
    parser.add_argument("--limit", type=int, default=25, help="Limit default universe size; set 0 for all")
    parser.add_argument("--workers", type=int, default=2, help="Concurrent provider checks")
    parser.add_argument("--output-dir", default="./market_provider_coverage", help="Directory for CSV/JSON report")
    parser.add_argument("--start", default=None, help="Price check start date. Defaults to --price-days before --end")
    parser.add_argument("--end", default=None, help="Price check end date. Defaults to today")
    parser.add_argument("--price-days", type=int, default=365, help="Recent price history window when --start is omitted")
    parser.add_argument("--env-file", default=".env", help="Optional .env file containing Alpha Vantage key")
    parser.add_argument("--alpha-vantage-api-key", default=None, help="Alpha Vantage API key")
    parser.add_argument("--alpha-vantage-cache-dir", default=ALPHA_VANTAGE_DEFAULT_CACHE_DIR, help="Alpha Vantage cache dir")
    parser.add_argument("--alpha-vantage-symbol-map", default=None, help="Optional Alpha Vantage symbol map CSV/JSON")
    parser.add_argument(
        "--alpha-vantage-requests-per-minute",
        type=int,
        default=ALPHA_VANTAGE_DEFAULT_REQUESTS_PER_MINUTE,
        help="Shared Alpha Vantage rate limit for equity Alpha Vantage client",
    )
    parser.add_argument("--skip-alpha-vantage", action="store_true", help="Only check yfinance")
    parser.add_argument("--skip-yfinance", action="store_true", help="Only check Alpha Vantage")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    os.makedirs(args.output_dir, exist_ok=True)
    frame, summary = run_coverage_check(args)

    stem = f"{args.asset_class}_provider_coverage"
    csv_path = os.path.join(args.output_dir, f"{stem}.csv")
    json_path = os.path.join(args.output_dir, f"{stem}_summary.json")
    frame.to_csv(csv_path, index=False)
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, default=str)

    print("\nCoverage summary")
    print(json.dumps(summary, indent=2, default=str))
    print(f"\nSaved CSV: {csv_path}")
    print(f"Saved summary: {json_path}")


if __name__ == "__main__":
    main()
