"""
Check India stock data availability across Alpha Vantage and yfinance.

This script is intentionally lighter than the full LambdaMART dataset builder:
it probes whether each India ticker has usable prices and fundamentals before
we spend hours building checkpoints.
"""

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd
import yfinance as yf

from investment_research.data.fundamental.datasetBuilder import (
    ALPHA_VANTAGE_DEFAULT_CACHE_DIR,
    ALPHA_VANTAGE_DEFAULT_REQUESTS_PER_MINUTE,
    AlphaVantageClient,
    _load_alpha_vantage_symbol_map,
    _load_env_api_key,
    _dedupe_tickers,
    load_india_universe_metadata,
)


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


def _alpha_report_count(payload: dict) -> int:
    reports = payload.get("annualReports", [])
    return len(reports) if isinstance(reports, list) else 0


def _alpha_message(payload: dict) -> str:
    message = AlphaVantageClient._alpha_vantage_message(payload)
    return message or ""


def _check_alpha_vantage(
    ticker: str,
    metadata: dict,
    client: Optional[AlphaVantageClient],
    skip_prices: bool,
    skip_fundamentals: bool,
) -> dict:
    result = {
        "alpha_symbol": "",
        "alpha_symbol_found": False,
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
    if client is None:
        result["alpha_error"] = "Alpha Vantage client not configured"
        return result

    try:
        if ticker in client.symbol_map:
            symbol = client.symbol_map[ticker]
        else:
            symbol = client.discover_symbol(ticker, metadata=metadata)
        result["alpha_symbol"] = symbol or ""
        result["alpha_symbol_found"] = bool(symbol)

        if not symbol:
            return result

        if not skip_prices:
            series = client.get_daily_adjusted_close(ticker)
            first_date, last_date, rows = _series_bounds(series)
            result.update(
                {
                    "alpha_price_rows": rows,
                    "alpha_price_first_date": first_date,
                    "alpha_price_last_date": last_date,
                    "alpha_has_prices": rows > 0,
                }
            )

        if not skip_fundamentals:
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
            result.update(
                {
                    "alpha_overview_ok": bool(overview.get("Symbol") or overview.get("Name")),
                    "alpha_income_reports": income_reports,
                    "alpha_balance_reports": balance_reports,
                    "alpha_cash_reports": cash_reports,
                    "alpha_has_fundamentals": (
                        income_reports > 0 and balance_reports > 0 and cash_reports > 0
                    ),
                    "alpha_message": " | ".join(messages[:3]),
                }
            )
    except Exception as exc:
        result["alpha_error"] = str(exc)
    return result


def _check_yfinance(ticker: str, start: str, end: str) -> dict:
    result = {
        "yf_price_rows": 0,
        "yf_price_first_date": "",
        "yf_price_last_date": "",
        "yf_has_prices": False,
        "yf_financial_cols": 0,
        "yf_balance_cols": 0,
        "yf_cashflow_cols": 0,
        "yf_has_fundamentals": False,
        "yf_error": "",
    }
    try:
        raw = yf.download(ticker, start=start, end=end, auto_adjust=True, progress=False, threads=False)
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
        result["yf_error"] = str(exc)
    return result


def _recommend(row: dict) -> str:
    if row["alpha_has_prices"] and row["alpha_has_fundamentals"]:
        return "alpha_vantage_full"
    if row["yf_has_prices"] and row["alpha_has_fundamentals"]:
        return "yfinance_prices_alpha_fundamentals"
    if row["yf_has_prices"] and row["yf_has_fundamentals"]:
        return "yfinance_full"
    if row["yf_has_prices"]:
        return "yfinance_prices_only"
    if row["alpha_has_prices"]:
        return "alpha_prices_only"
    return "missing_or_unusable"


def _build_alpha_client(args) -> Optional[AlphaVantageClient]:
    if args.skip_alpha_vantage:
        return None
    api_key = args.alpha_vantage_api_key or _load_env_api_key(args.env_file)
    if not api_key:
        return None
    symbol_map = _load_alpha_vantage_symbol_map(args.alpha_vantage_symbol_map)
    return AlphaVantageClient(
        api_key=api_key,
        cache_dir=args.alpha_vantage_cache_dir,
        symbol_map=symbol_map,
        max_requests_per_minute=args.alpha_vantage_requests_per_minute,
        auto_resolve_symbols=not args.skip_alpha_vantage_symbol_search,
    )


def run_coverage_check(args) -> tuple[pd.DataFrame, dict]:
    if args.tickers:
        requested = [ticker.strip() for ticker in args.tickers.split(",") if ticker.strip()]
        tickers = [ticker if ticker.endswith(".NS") else f"{ticker}.NS" for ticker in requested]
        metadata = {}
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

    client = _build_alpha_client(args)
    end = args.end or datetime.now().date().isoformat()
    start = args.start or (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=args.price_days)).date().isoformat()

    def check_one(ticker: str) -> dict:
        meta = metadata.get(ticker, {})
        row = {
            "ticker": ticker,
            "nse_symbol": meta.get("nse_symbol", ticker.replace(".NS", "")),
            "company_name": meta.get("company_name", ""),
            "sector": meta.get("sector", ""),
            "industry": meta.get("industry", ""),
        }
        row.update(
            _check_alpha_vantage(
                ticker,
                metadata=meta,
                client=client,
                skip_prices=args.skip_alpha_prices,
                skip_fundamentals=args.skip_alpha_fundamentals,
            )
        )
        if args.skip_yfinance:
            row.update(
                {
                    "yf_price_rows": 0,
                    "yf_price_first_date": "",
                    "yf_price_last_date": "",
                    "yf_has_prices": False,
                    "yf_financial_cols": 0,
                    "yf_balance_cols": 0,
                    "yf_cashflow_cols": 0,
                    "yf_has_fundamentals": False,
                    "yf_error": "Skipped",
                }
            )
        else:
            row.update(_check_yfinance(ticker, start=start, end=end))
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
    summary = {
        "checked_tickers": int(len(frame)),
        "alpha_symbol_found": int(frame["alpha_symbol_found"].sum()) if "alpha_symbol_found" in frame else 0,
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
        description="Check India ticker availability in Alpha Vantage and yfinance."
    )
    parser.add_argument("--tickers", default=None, help="Comma-separated ticker override, e.g. RELIANCE.NS,TCS.NS")
    parser.add_argument("--limit", type=int, default=25, help="Limit universe size for a quick check; use 500 for full Nifty 500")
    parser.add_argument("--workers", type=int, default=2, help="Concurrent provider checks")
    parser.add_argument("--output-dir", default="./india_provider_coverage", help="Directory for CSV/JSON report")
    parser.add_argument("--start", default=None, help="Price check start date. Defaults to --price-days before --end")
    parser.add_argument("--end", default=None, help="Price check end date. Defaults to today")
    parser.add_argument("--price-days", type=int, default=365, help="Recent price history window when --start is omitted")
    parser.add_argument("--india-universe-csv", default=None, help="Local NSE-style constituent CSV")
    parser.add_argument(
        "--india-universe-url",
        default=None,
        help="NSE-style constituent CSV URL. Defaults to datasetBuilder Nifty 500 URL.",
    )
    parser.add_argument("--india-universe-size", type=int, default=500, help="India universe size to load")
    parser.add_argument("--env-file", default=".env", help="Optional .env file containing Alpha Vantage key")
    parser.add_argument("--alpha-vantage-api-key", default=None, help="Alpha Vantage API key")
    parser.add_argument("--alpha-vantage-cache-dir", default=ALPHA_VANTAGE_DEFAULT_CACHE_DIR, help="Alpha Vantage cache dir")
    parser.add_argument("--alpha-vantage-symbol-map", default=None, help="Optional Alpha Vantage symbol map CSV/JSON")
    parser.add_argument(
        "--alpha-vantage-requests-per-minute",
        type=int,
        default=ALPHA_VANTAGE_DEFAULT_REQUESTS_PER_MINUTE,
        help="Shared Alpha Vantage rate limit across workers",
    )
    parser.add_argument("--skip-alpha-vantage", action="store_true", help="Only check yfinance")
    parser.add_argument("--skip-alpha-vantage-symbol-search", action="store_true", help="Disable Alpha Vantage SYMBOL_SEARCH")
    parser.add_argument("--skip-alpha-prices", action="store_true", help="Skip Alpha Vantage daily adjusted price check")
    parser.add_argument("--skip-alpha-fundamentals", action="store_true", help="Skip Alpha Vantage statement endpoint checks")
    parser.add_argument("--skip-yfinance", action="store_true", help="Only check Alpha Vantage")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    os.makedirs(args.output_dir, exist_ok=True)
    frame, summary = run_coverage_check(args)

    csv_path = os.path.join(args.output_dir, "india_provider_coverage.csv")
    json_path = os.path.join(args.output_dir, "india_provider_coverage_summary.json")
    frame.to_csv(csv_path, index=False)
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, default=str)

    print("\nCoverage summary")
    print(json.dumps(summary, indent=2, default=str))
    print(f"\nSaved CSV: {csv_path}")
    print(f"Saved summary: {json_path}")


if __name__ == "__main__":
    main()
