"""
Check yfinance coverage for the Indian Nifty 500 universe.

This is a lightweight preflight script: it does not save data, it only reports
whether yfinance is supplying prices, metadata, and statement tables for each
stock.
"""

import argparse
import logging
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import pandas as pd
import yfinance as yf

from investment_research.data.fundamental.datasetBuilder import (
    _dedupe_tickers,
    load_india_universe_metadata,
)


def _quiet_yfinance_logs() -> None:
    """Suppress yfinance's noisy internal HTTP/crumb errors during coverage checks."""
    for logger_name in ("yfinance", "yfinance.scrapers", "yfinance.data"):
        logger = logging.getLogger(logger_name)
        logger.setLevel(logging.CRITICAL)
        logger.propagate = False


def _safe_col_count(frame) -> int:
    try:
        return int(frame.shape[1]) if frame is not None else 0
    except Exception:
        return 0


def _has_any_columns(*frames) -> bool:
    return any(_safe_col_count(frame) > 0 for frame in frames)


def _safe_yfinance_table(stock: yf.Ticker, attr_name: str) -> tuple[pd.DataFrame, str]:
    """Fetch one yfinance table without letting crumb/auth failures stop the run."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            frame = getattr(stock, attr_name, pd.DataFrame())
        if frame is None:
            return pd.DataFrame(), ""
        return frame, ""
    except Exception as exc:
        return pd.DataFrame(), str(exc)


def _safe_yfinance_info(stock: yf.Ticker) -> tuple[dict, dict, str]:
    """Fetch yfinance info/fast_info defensively."""
    info = {}
    fast_info = {}
    errors = []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            info = stock.info or {}
    except Exception as exc:
        errors.append(f"info: {exc}")
        info = {}

    try:
        raw_fast_info = stock.fast_info or {}
        if hasattr(raw_fast_info, "items"):
            fast_info = dict(raw_fast_info.items())
        else:
            fast_info = {}
    except Exception as exc:
        errors.append(f"fast_info: {exc}")
        fast_info = {}

    return info, fast_info, " | ".join(errors)


def _check_one_ticker(ticker: str, metadata: dict, start: str, end: str) -> dict:
    result = {
        "ticker": ticker,
        "company_name": metadata.get("company_name", ""),
        "sector": metadata.get("sector", ""),
        "industry": metadata.get("industry", ""),
        "price_rows": 0,
        "price_first_date": "",
        "price_last_date": "",
        "has_prices": False,
        "has_info": False,
        "has_sector": False,
        "has_market_cap": False,
        "annual_financial_cols": 0,
        "annual_balance_cols": 0,
        "annual_cashflow_cols": 0,
        "quarterly_financial_cols": 0,
        "quarterly_balance_cols": 0,
        "quarterly_cashflow_cols": 0,
        "has_income_statement": False,
        "has_balance_sheet": False,
        "has_cashflow": False,
        "has_statement_set": False,
        "usable_for_dataset": False,
        "price_error": "",
        "info_error": "",
        "statement_error": "",
        "error": "",
    }

    try:
        try:
            raw = yf.download(
                ticker,
                start=start,
                end=end,
                auto_adjust=True,
                progress=False,
                threads=False,
            )
        except Exception as exc:
            result["price_error"] = str(exc)
            raw = pd.DataFrame()

        if raw is not None and not raw.empty and "Close" in raw.columns:
            close = raw["Close"].dropna().sort_index()
            if not close.empty:
                result.update(
                    {
                        "price_rows": int(close.shape[0]),
                        "price_first_date": close.index.min().date().isoformat(),
                        "price_last_date": close.index.max().date().isoformat(),
                        "has_prices": True,
                    }
                )

        stock = yf.Ticker(ticker)
        info, fast_info, info_error = _safe_yfinance_info(stock)

        result["has_info"] = bool(info)
        result["info_error"] = info_error
        result["has_sector"] = bool(info.get("sector") or metadata.get("sector"))
        result["has_market_cap"] = pd.notna(info.get("marketCap")) or pd.notna(fast_info.get("market_cap"))

        annual_financials, annual_financials_error = _safe_yfinance_table(stock, "financials")
        annual_balance, annual_balance_error = _safe_yfinance_table(stock, "balance_sheet")
        annual_cashflow, annual_cashflow_error = _safe_yfinance_table(stock, "cashflow")
        quarterly_financials, quarterly_financials_error = _safe_yfinance_table(stock, "quarterly_financials")
        quarterly_balance, quarterly_balance_error = _safe_yfinance_table(stock, "quarterly_balance_sheet")
        quarterly_cashflow, quarterly_cashflow_error = _safe_yfinance_table(stock, "quarterly_cashflow")

        statement_errors = [
            err for err in (
                annual_financials_error,
                annual_balance_error,
                annual_cashflow_error,
                quarterly_financials_error,
                quarterly_balance_error,
                quarterly_cashflow_error,
            )
            if err
        ]
        result["statement_error"] = " | ".join(statement_errors[:3])

        result.update(
            {
                "annual_financial_cols": _safe_col_count(annual_financials),
                "annual_balance_cols": _safe_col_count(annual_balance),
                "annual_cashflow_cols": _safe_col_count(annual_cashflow),
                "quarterly_financial_cols": _safe_col_count(quarterly_financials),
                "quarterly_balance_cols": _safe_col_count(quarterly_balance),
                "quarterly_cashflow_cols": _safe_col_count(quarterly_cashflow),
            }
        )

        result["has_income_statement"] = _has_any_columns(annual_financials, quarterly_financials)
        result["has_balance_sheet"] = _has_any_columns(annual_balance, quarterly_balance)
        result["has_cashflow"] = _has_any_columns(annual_cashflow, quarterly_cashflow)
        result["has_statement_set"] = (
            result["has_income_statement"]
            and result["has_balance_sheet"]
            and result["has_cashflow"]
        )
        result["usable_for_dataset"] = result["has_prices"] and result["has_statement_set"]
    except Exception as exc:
        result["error"] = str(exc)

    return result


def _print_missing(title: str, frame: pd.DataFrame, mask_col: str, max_items: int) -> None:
    missing = frame.loc[~frame[mask_col], "ticker"].tolist()
    print(f"\n{title}: {len(missing)}")
    if missing:
        print(", ".join(missing[:max_items]))
        if len(missing) > max_items:
            print(f"... plus {len(missing) - max_items} more")


def run_check(args) -> pd.DataFrame:
    if args.tickers:
        tickers = [
            item.strip().upper() if item.strip().upper().endswith(".NS") else f"{item.strip().upper()}.NS"
            for item in args.tickers.split(",")
            if item.strip()
        ]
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

    end = args.end or datetime.now().date().isoformat()
    start = args.start or (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=args.price_days)).date().isoformat()

    print(f"Checking yfinance India coverage for {len(tickers)} tickers")
    print(f"Price window: {start} -> {end}")

    rows = []
    workers = max(1, int(args.workers or 1))
    if workers == 1:
        for idx, ticker in enumerate(tickers, start=1):
            rows.append(_check_one_ticker(ticker, metadata.get(ticker, {}), start, end))
            print(f"[{idx}/{len(tickers)}] {ticker}")
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(_check_one_ticker, ticker, metadata.get(ticker, {}), start, end): ticker
                for ticker in tickers
            }
            for idx, future in enumerate(as_completed(futures), start=1):
                rows.append(future.result())
                print(f"[{idx}/{len(tickers)}] {futures[future]}")

    return pd.DataFrame(rows).sort_values("ticker").reset_index(drop=True)


def print_summary(frame: pd.DataFrame, max_missing: int) -> None:
    total = len(frame)
    counts = {
        "has_prices": int(frame["has_prices"].sum()),
        "has_info": int(frame["has_info"].sum()),
        "has_sector": int(frame["has_sector"].sum()),
        "has_market_cap": int(frame["has_market_cap"].sum()),
        "has_income_statement": int(frame["has_income_statement"].sum()),
        "has_balance_sheet": int(frame["has_balance_sheet"].sum()),
        "has_cashflow": int(frame["has_cashflow"].sum()),
        "has_statement_set": int(frame["has_statement_set"].sum()),
        "usable_for_dataset": int(frame["usable_for_dataset"].sum()),
    }

    print("\nYfinance coverage summary")
    for key, value in counts.items():
        pct = (value / total * 100.0) if total else 0.0
        print(f"  {key:24s} {value:4d}/{total:<4d} ({pct:5.1f}%)")

    _print_missing("Missing prices", frame, "has_prices", max_missing)
    _print_missing("Missing complete statement set", frame, "has_statement_set", max_missing)
    _print_missing("Not usable for dataset", frame, "usable_for_dataset", max_missing)

    error_cols = ["price_error", "info_error", "statement_error", "error"]
    error_mask = frame[error_cols].fillna("").astype(str).apply(lambda row: any(len(v) > 0 for v in row), axis=1)
    errors = frame.loc[error_mask, ["ticker", *error_cols]]
    print(f"\nErrors: {len(errors)}")
    if not errors.empty:
        for _, row in errors.head(max_missing).iterrows():
            messages = [
                str(row[col])
                for col in error_cols
                if str(row[col])
            ]
            print(f"  {row['ticker']}: {' | '.join(messages[:2])}")
        if len(errors) > max_missing:
            print(f"  ... plus {len(errors) - max_missing} more")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check whether yfinance supplies prices and fundamentals for Indian stocks."
    )
    parser.add_argument("--tickers", default=None, help="Comma-separated ticker override, e.g. RELIANCE.NS,TCS.NS")
    parser.add_argument("--limit", type=int, default=0, help="Limit universe size; default 0 checks all loaded tickers")
    parser.add_argument("--workers", type=int, default=2, help="Concurrent yfinance checks")
    parser.add_argument("--start", default=None, help="Price check start date. Defaults to --price-days before --end")
    parser.add_argument("--end", default=None, help="Price check end date. Defaults to today")
    parser.add_argument("--price-days", type=int, default=365, help="Recent price history window when --start is omitted")
    parser.add_argument("--india-universe-csv", default=None, help="Local NSE-style constituent CSV")
    parser.add_argument(
        "--india-universe-url",
        default=None,
        help="NSE-style constituent CSV URL. Defaults to the dataset builder Nifty 500 URL.",
    )
    parser.add_argument("--india-universe-size", type=int, default=500, help="India universe size to load")
    parser.add_argument("--max-missing", type=int, default=80, help="Maximum missing tickers to print per category")
    parser.add_argument("--show-yfinance-logs", action="store_true",
                        help="Show yfinance internal HTTP/crumb logs instead of suppressing them")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    if not args.show_yfinance_logs:
        _quiet_yfinance_logs()
    frame = run_check(args)
    print_summary(frame, max_missing=args.max_missing)


if __name__ == "__main__":
    main()
