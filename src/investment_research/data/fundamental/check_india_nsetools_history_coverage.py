"""
Check whether nsetools can support a 20-year India LambdaMART price universe.

The goal of this script is deliberately narrow: verify whether the installed
``nsetools`` package can cover the current Nifty 500 universe and whether it
exposes any true historical OHLC API.  It does not save market data.
"""

from __future__ import annotations

import argparse
import inspect
import io
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable
import zipfile

import pandas as pd
import requests

from investment_research.data.fundamental.datasetBuilder import (
    _dedupe_tickers,
    load_india_universe_metadata,
)


HISTORY_METHOD_HINTS = (
    "history",
    "historical",
    "bhav",
    "ohlc",
    "chart",
    "price",
)

BHAVCOPY_REQUIRED_COLUMNS = {
    "SYMBOL",
    "SERIES",
    "OPEN",
    "HIGH",
    "LOW",
    "CLOSE",
    "TOTTRDQTY",
    "TIMESTAMP",
}

BHAVCOPY_URL_TEMPLATES = (
    "https://archives.nseindia.com/content/historical/EQUITIES/{year}/{mon}/cm{day}{mon}{year}bhav.csv.zip",
    "https://www.nseindia.com/content/historical/EQUITIES/{year}/{mon}/cm{day}{mon}{year}bhav.csv.zip",
    "https://www1.nseindia.com/content/historical/EQUITIES/{year}/{mon}/cm{day}{mon}{year}bhav.csv.zip",
)

NSE_HEADERS = {
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "X-Requested-With": "XMLHttpRequest",
}


def _nsetools_symbol_from_ticker(ticker: str, metadata: dict | None = None) -> str:
    """Convert a project India ticker such as RELIANCE.NS to an nsetools symbol."""
    metadata = metadata or {}
    symbol = str(metadata.get("nse_symbol") or ticker or "").strip().upper()
    for suffix in (".NS", ".NSE", ".BO", ".BSE"):
        if symbol.endswith(suffix):
            symbol = symbol[: -len(suffix)]
    return symbol


def _stock_code_set_from_payload(payload: Any) -> set[str]:
    """Normalize nsetools get_stock_codes() output into a symbol set."""
    if payload is None:
        return set()
    if isinstance(payload, dict):
        return {
            str(key).strip().upper()
            for key in payload
            if str(key).strip().upper() not in {"", "SYMBOL"}
        }
    if isinstance(payload, pd.DataFrame):
        for col in ("SYMBOL", "symbol", "Symbol"):
            if col in payload.columns:
                return {
                    str(value).strip().upper()
                    for value in payload[col].dropna().tolist()
                    if str(value).strip()
                }
        return {
            str(value).strip().upper()
            for value in payload.index.dropna().tolist()
            if str(value).strip().upper() not in {"", "SYMBOL"}
        }
    if isinstance(payload, (list, tuple, set)):
        return {
            str(value).strip().upper()
            for value in payload
            if str(value).strip().upper() not in {"", "SYMBOL"}
        }
    return set()


def _call_get_stock_codes(nse_client: Any) -> tuple[set[str], str]:
    """Call get_stock_codes defensively across nsetools versions."""
    method = getattr(nse_client, "get_stock_codes", None)
    if not callable(method):
        return set(), "nsetools client does not expose get_stock_codes()."

    attempts = (
        {"cached": False},
        {"cached": True},
        {},
    )
    last_error = ""
    for kwargs in attempts:
        try:
            return _stock_code_set_from_payload(method(**kwargs)), ""
        except TypeError as exc:
            last_error = str(exc)
            continue
        except Exception as exc:  # pragma: no cover - live provider dependent
            last_error = str(exc)
            continue
    return set(), last_error


def _call_get_index_list(nse_client: Any) -> tuple[list[str], str]:
    method = getattr(nse_client, "get_index_list", None)
    if not callable(method):
        return [], "nsetools client does not expose get_index_list()."
    try:
        payload = method()
    except Exception as exc:  # pragma: no cover - live provider dependent
        return [], str(exc)
    if payload is None:
        return [], ""
    if isinstance(payload, dict):
        values: Iterable[Any] = payload.keys()
    else:
        values = payload
    return sorted({str(value).strip() for value in values if str(value).strip()}), ""


def _detect_history_methods(nse_client: Any) -> list[dict[str, str]]:
    """Find methods that look like they might provide historical price data."""
    methods: list[dict[str, str]] = []
    for name in sorted(dir(nse_client)):
        if name.startswith("_"):
            continue
        lowered = name.lower()
        if not any(hint in lowered for hint in HISTORY_METHOD_HINTS):
            continue
        value = getattr(nse_client, name, None)
        if not callable(value):
            continue
        try:
            signature = str(inspect.signature(value))
        except (TypeError, ValueError):
            signature = ""
        methods.append({"name": name, "signature": signature})
    return methods


def _probe_quote(nse_client: Any, symbol: str) -> tuple[bool, str]:
    method = getattr(nse_client, "get_quote", None)
    if not callable(method):
        return False, "nsetools client does not expose get_quote()."
    try:
        payload = method(symbol)
    except Exception as exc:  # pragma: no cover - live provider dependent
        return False, str(exc)
    return bool(payload), ""


def _inspect_bhavcopy_support() -> dict[str, Any]:
    """Inspect nsetools' exchange-wide bhavcopy downloader without making it authoritative."""
    support = {
        "module_available": False,
        "classes": [],
        "base_url": "",
        "note": (
            "nsetools exposes quote/index APIs on Nse. Historical equity prices, when present, "
            "come from exchange-wide bhavcopy archives rather than a per-stock 20-year API."
        ),
    }
    try:
        from nsetools import urls  # type: ignore
        import nsetools.downloader as downloader  # type: ignore
    except Exception as exc:
        support["error"] = str(exc)
        return support

    support["module_available"] = True
    support["base_url"] = getattr(urls, "BHAVCOPY_BASE_URL", "")
    for name in sorted(dir(downloader)):
        value = getattr(downloader, name)
        if inspect.isclass(value) and "Bhavcopy" in name:
            try:
                signature = str(inspect.signature(value))
            except (TypeError, ValueError):
                signature = ""
            support["classes"].append({"name": name, "signature": signature})
    return support


def _bhavcopy_url(target: date, template: str) -> str:
    mon = target.strftime("%b").upper()
    return template.format(
        year=target.year,
        mon=mon,
        day=target.strftime("%d"),
    )


def _bhavcopy_filename(target: date) -> str:
    return f"cm{target.strftime('%d')}{target.strftime('%b').upper()}{target.year}bhav.csv"


def _candidate_business_days(anchor: date, lookback_days: int) -> list[date]:
    """Return anchor and prior weekdays so holidays/weekends do not fail the probe too eagerly."""
    candidates = []
    for offset in range(max(0, lookback_days) + 1):
        candidate = anchor - timedelta(days=offset)
        if candidate.weekday() < 5:
            candidates.append(candidate)
    return candidates


def _probe_dates(start: date, end: date, frequency: str) -> list[date]:
    """Build representative dates for the requested 20-year availability probe."""
    if frequency == "start_only":
        return [start]
    if frequency == "endpoints":
        return [start, end]
    if frequency == "full":
        return [item.date() for item in pd.bdate_range(start=start, end=end)]

    freq_map = {
        "yearly": "12MS",
        "quarterly": "QS",
        "monthly": "MS",
    }
    dates = [item.date() for item in pd.date_range(start=start, end=end, freq=freq_map[frequency])]
    if start not in dates:
        dates.insert(0, start)
    if end not in dates:
        dates.append(end)
    return sorted(set(dates))


def _download_bhavcopy_frame(
    target: date,
    timeout: float,
    verify_tls: bool,
) -> tuple[pd.DataFrame | None, str, str]:
    """Download and parse one NSE bhavcopy zip for a date without saving market data."""
    expected_name = _bhavcopy_filename(target)
    errors = []
    for template in BHAVCOPY_URL_TEMPLATES:
        url = _bhavcopy_url(target, template)
        try:
            response = requests.get(url, headers=NSE_HEADERS, timeout=timeout, verify=verify_tls)
            if response.status_code != 200:
                errors.append(f"{url}: HTTP {response.status_code}")
                continue
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                names = archive.namelist()
                csv_name = expected_name if expected_name in names else next(
                    (name for name in names if name.lower().endswith(".csv")),
                    "",
                )
                if not csv_name:
                    errors.append(f"{url}: zip contained no CSV")
                    continue
                with archive.open(csv_name) as handle:
                    frame = pd.read_csv(handle)
            return frame, url, ""
        except Exception as exc:  # pragma: no cover - live provider dependent
            errors.append(f"{url}: {type(exc).__name__}: {exc}")
    return None, "", " | ".join(errors)


def _probe_bhavcopy_history(
    symbols: set[str],
    start: date,
    end: date,
    frequency: str,
    lookback_days: int,
    timeout: float,
    verify_tls: bool,
    max_probe_dates: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    probe_dates = _probe_dates(start, end, frequency)
    if max_probe_dates > 0:
        probe_dates = probe_dates[:max_probe_dates]

    rows: list[dict[str, Any]] = []
    seen_any: set[str] = set()
    seen_first_available: set[str] = set()
    first_available_date = None

    for anchor in probe_dates:
        row: dict[str, Any] = {
            "requested_date": anchor.isoformat(),
            "resolved_date": None,
            "available": False,
            "url": "",
            "row_count": 0,
            "required_columns_present": False,
            "matched_symbols": 0,
            "matched_symbol_pct": 0.0,
            "error": "",
        }
        for candidate in _candidate_business_days(anchor, lookback_days):
            frame, url, error = _download_bhavcopy_frame(candidate, timeout=timeout, verify_tls=verify_tls)
            if frame is None:
                row["error"] = error
                continue

            columns = {str(col).strip().upper() for col in frame.columns}
            required_present = BHAVCOPY_REQUIRED_COLUMNS.issubset(columns)
            symbol_col = next((col for col in frame.columns if str(col).strip().upper() == "SYMBOL"), None)
            series_col = next((col for col in frame.columns if str(col).strip().upper() == "SERIES"), None)
            symbols_on_date: set[str] = set()
            if symbol_col is not None:
                usable = frame
                if series_col is not None:
                    usable = usable[usable[series_col].astype(str).str.upper().eq("EQ")]
                symbols_on_date = {
                    str(value).strip().upper()
                    for value in usable[symbol_col].dropna().tolist()
                    if str(value).strip()
                }

            matched = symbols & symbols_on_date
            seen_any.update(matched)
            if first_available_date is None:
                first_available_date = candidate
                seen_first_available = set(matched)

            row.update(
                {
                    "resolved_date": candidate.isoformat(),
                    "available": True,
                    "url": url,
                    "row_count": int(len(frame)),
                    "required_columns_present": required_present,
                    "matched_symbols": int(len(matched)),
                    "matched_symbol_pct": round(len(matched) / len(symbols) * 100.0, 3) if symbols else 0.0,
                    "error": "",
                }
            )
            break
        rows.append(row)

    summary = {
        "probe_frequency": frequency,
        "probe_dates_requested": len(probe_dates),
        "probe_dates_available": int(sum(1 for row in rows if row["available"])),
        "first_available_bhavcopy_date": first_available_date.isoformat() if first_available_date else None,
        "first_available_symbol_matches": len(seen_first_available),
        "first_available_symbol_match_pct": round(len(seen_first_available) / len(symbols) * 100.0, 3) if symbols else 0.0,
        "symbols_seen_any_probe": len(seen_any),
        "symbols_seen_any_probe_pct": round(len(seen_any) / len(symbols) * 100.0, 3) if symbols else 0.0,
        "all_probe_dates_available": bool(rows) and all(row["available"] for row in rows),
        "all_probe_dates_have_required_columns": bool(rows) and all(
            row["required_columns_present"] for row in rows if row["available"]
        ),
    }
    return rows, summary


def _load_universe(args: argparse.Namespace) -> tuple[list[str], dict[str, dict]]:
    if args.tickers:
        tickers = [
            item.strip().upper() if item.strip().upper().endswith(".NS") else f"{item.strip().upper()}.NS"
            for item in args.tickers.split(",")
            if item.strip()
        ]
        return _dedupe_tickers(tickers), {}

    return load_india_universe_metadata(
        universe_csv=args.india_universe_csv,
        universe_url=args.india_universe_url,
        target_size=args.india_universe_size,
        index_name=args.index_name,
    )


def run_check(args: argparse.Namespace) -> dict[str, Any]:
    tickers, metadata = _load_universe(args)
    tickers = _dedupe_tickers(tickers)
    if args.limit:
        tickers = tickers[: args.limit]

    today = date.fromisoformat(args.end) if args.end else date.today()
    start = today - timedelta(days=int(args.lookback_years * 365.25))

    universe_rows = [
        {
            "ticker": ticker,
            "nse_symbol": _nsetools_symbol_from_ticker(ticker, metadata.get(ticker, {})),
            "company_name": metadata.get(ticker, {}).get("company_name", ""),
            "sector": metadata.get(ticker, {}).get("sector", ""),
            "index_membership": metadata.get(ticker, {}).get("index_membership", args.index_name),
        }
        for ticker in tickers
    ]
    universe_symbols = {item["nse_symbol"] for item in universe_rows if item["nse_symbol"]}
    bhavcopy_support = _inspect_bhavcopy_support()

    try:
        from nsetools import Nse  # type: ignore
    except ImportError as exc:
        return {
            "package_installed": False,
            "package_error": str(exc),
            "universe_size": len(universe_rows),
            "requested_lookback_years": args.lookback_years,
            "target_start_date": start.isoformat(),
            "target_end_date": today.isoformat(),
            "bhavcopy_support": bhavcopy_support,
            "can_extract_20y_prices": False,
            "strict_500_symbol_20y_coverage": False,
            "verdict": (
                "nsetools is not installed in this environment. Install it first, then rerun this "
                "script to test live NSE symbol and quote coverage."
            ),
            "universe_preview": universe_rows[: min(10, len(universe_rows))],
        }

    try:
        nse_client = Nse()
    except Exception as exc:  # pragma: no cover - live provider dependent
        nse_client = None
        nse_init_error = str(exc)
    else:
        nse_init_error = ""

    if nse_client is not None:
        stock_codes, stock_code_error = _call_get_stock_codes(nse_client)
        index_list, index_error = _call_get_index_list(nse_client)
        history_methods = _detect_history_methods(nse_client)
    else:
        stock_codes = set()
        stock_code_error = nse_init_error
        index_list = []
        index_error = nse_init_error
        history_methods = []

    quote_rows = []
    quote_sample = universe_rows[: max(0, int(args.quote_sample_size))]
    if nse_client is not None:
        for item in quote_sample:
            has_quote, quote_error = _probe_quote(nse_client, item["nse_symbol"])
            quote_rows.append(
                {
                    "ticker": item["ticker"],
                    "nse_symbol": item["nse_symbol"],
                    "has_quote": has_quote,
                    "quote_error": quote_error,
                }
            )
    elif quote_sample:
        quote_rows.append(
            {
                "ticker": quote_sample[0]["ticker"],
                "nse_symbol": quote_sample[0]["nse_symbol"],
                "has_quote": False,
                "quote_error": nse_init_error,
            }
        )

    coverage_rows = []
    for item in universe_rows:
        symbol = item["nse_symbol"]
        coverage_rows.append(
            {
                **item,
                "in_nsetools_stock_codes": symbol in stock_codes if stock_codes else None,
            }
        )

    coverage = pd.DataFrame(coverage_rows)
    stock_code_matches = (
        int(coverage["in_nsetools_stock_codes"].fillna(False).sum())
        if "in_nsetools_stock_codes" in coverage
        else 0
    )
    quote_frame = pd.DataFrame(quote_rows)
    quote_successes = int(quote_frame["has_quote"].sum()) if not quote_frame.empty else 0

    bhavcopy_rows, bhavcopy_summary = _probe_bhavcopy_history(
        symbols=universe_symbols,
        start=start,
        end=today,
        frequency=args.probe_frequency,
        lookback_days=args.probe_lookback_days,
        timeout=args.timeout,
        verify_tls=not args.no_verify_tls,
        max_probe_dates=args.max_probe_dates,
    )
    bhavcopy_frame = pd.DataFrame(bhavcopy_rows)

    nse_history_methods_available = bool(history_methods)
    bhavcopy_available = bool(
        bhavcopy_summary["probe_dates_available"] > 0
        and bhavcopy_summary["all_probe_dates_have_required_columns"]
    )
    strict_500_symbol_20y_coverage = bool(
        bhavcopy_available
        and bhavcopy_summary["first_available_symbol_matches"] == len(universe_symbols)
        and len(universe_symbols) >= int(args.india_universe_size)
    )
    can_extract_20y_prices = bool(
        bhavcopy_available
        and bhavcopy_summary["first_available_bhavcopy_date"] is not None
    )

    if not can_extract_20y_prices:
        verdict = (
            "nsetools did not prove a usable 20-year bhavcopy price source in this run. "
            "Do not switch datasetBuilder to nsetools until bhavcopy probes pass."
        )
    elif strict_500_symbol_20y_coverage:
        verdict = (
            "nsetools/NSE bhavcopy probes passed and all current universe symbols were present at the "
            "first available historical probe date. It can be considered for price-history integration."
        )
    else:
        verdict = (
            "nsetools/NSE bhavcopy probes can retrieve historical exchange-wide OHLC files, but not every "
            "current index constituent appears at the 20-year start. This is expected for newer listings, "
            "so datasetBuilder must allow shorter per-stock history instead of assuming 500 stocks all have "
            "full 20-year coverage."
        )

    result = {
        "package_installed": True,
        "nse_client_initialized": nse_client is not None,
        "nse_client_error": nse_init_error,
        "universe_size": len(universe_rows),
        "unique_nse_symbol_count": len(universe_symbols),
        "requested_lookback_years": args.lookback_years,
        "target_start_date": start.isoformat(),
        "target_end_date": today.isoformat(),
        "stock_code_count": len(stock_codes),
        "stock_code_error": stock_code_error,
        "stock_code_matches": stock_code_matches,
        "stock_code_match_pct": round(stock_code_matches / len(universe_rows) * 100.0, 3) if universe_rows else 0.0,
        "index_count": len(index_list),
        "index_error": index_error,
        "index_preview": index_list[:20],
        "quote_sample_size": len(quote_rows),
        "quote_successes": quote_successes,
        "quote_success_pct": round(quote_successes / len(quote_rows) * 100.0, 3) if quote_rows else None,
        "nse_history_methods_available": nse_history_methods_available,
        "history_candidate_methods": history_methods,
        "bhavcopy_support": bhavcopy_support,
        "bhavcopy_summary": bhavcopy_summary,
        "can_extract_20y_prices": can_extract_20y_prices,
        "strict_500_symbol_20y_coverage": strict_500_symbol_20y_coverage,
        "verdict": verdict,
    }

    if args.output_csv:
        output_path = Path(args.output_csv)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        coverage.to_csv(output_path, index=False)
        result["coverage_csv"] = str(output_path)
    if args.quote_output_csv and not quote_frame.empty:
        output_path = Path(args.quote_output_csv)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        quote_frame.to_csv(output_path, index=False)
        result["quote_csv"] = str(output_path)
    if args.bhavcopy_output_csv and not bhavcopy_frame.empty:
        output_path = Path(args.bhavcopy_output_csv)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        bhavcopy_frame.to_csv(output_path, index=False)
        result["bhavcopy_csv"] = str(output_path)
    if args.output_json:
        output_path = Path(args.output_json)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        result["summary_json"] = str(output_path)

    return result


def print_summary(result: dict[str, Any]) -> None:
    print("\nnsetools India 20-year history coverage check")
    print(f"  package_installed: {result.get('package_installed')}")
    print(f"  universe_size: {result.get('universe_size')}")
    print(
        "  target_window: "
        f"{result.get('target_start_date')} -> {result.get('target_end_date')} "
        f"({result.get('requested_lookback_years')} years)"
    )

    if not result.get("package_installed"):
        print(f"  package_error: {result.get('package_error')}")
        print(f"  can_extract_20y_prices: {result.get('can_extract_20y_prices')}")
        print(f"\nVerdict: {result.get('verdict')}")
        return

    print(f"  nse_client_initialized: {result.get('nse_client_initialized')}")
    if result.get("nse_client_error"):
        print(f"  nse_client_error: {result.get('nse_client_error')}")
    print(
        "  stock_code_matches: "
        f"{result.get('stock_code_matches')}/{result.get('universe_size')} "
        f"({result.get('stock_code_match_pct')}%)"
    )
    print(f"  stock_code_count: {result.get('stock_code_count')}")
    if result.get("stock_code_error"):
        print(f"  stock_code_error: {result.get('stock_code_error')}")
    print(
        "  quote_sample: "
        f"{result.get('quote_successes')}/{result.get('quote_sample_size')} "
        f"({result.get('quote_success_pct')}%)"
    )
    print(f"  index_count: {result.get('index_count')}")
    if result.get("index_error"):
        print(f"  index_error: {result.get('index_error')}")
    print(f"  nse_history_methods_available: {result.get('nse_history_methods_available')}")

    bhavcopy_support = result.get("bhavcopy_support") or {}
    print(f"  bhavcopy_module_available: {bhavcopy_support.get('module_available')}")
    if bhavcopy_support.get("classes"):
        print(
            "  bhavcopy_classes: "
            + ", ".join(item.get("name", "") for item in bhavcopy_support.get("classes", []))
        )

    bhavcopy = result.get("bhavcopy_summary") or {}
    print(
        "  bhavcopy_probe_dates: "
        f"{bhavcopy.get('probe_dates_available')}/{bhavcopy.get('probe_dates_requested')} "
        f"available ({bhavcopy.get('probe_frequency')})"
    )
    print(f"  first_available_bhavcopy_date: {bhavcopy.get('first_available_bhavcopy_date')}")
    print(
        "  first_available_symbol_matches: "
        f"{bhavcopy.get('first_available_symbol_matches')}/{result.get('unique_nse_symbol_count')} "
        f"({bhavcopy.get('first_available_symbol_match_pct')}%)"
    )
    print(
        "  symbols_seen_any_probe: "
        f"{bhavcopy.get('symbols_seen_any_probe')}/{result.get('unique_nse_symbol_count')} "
        f"({bhavcopy.get('symbols_seen_any_probe_pct')}%)"
    )
    print(f"  can_extract_20y_prices: {result.get('can_extract_20y_prices')}")
    print(f"  strict_500_symbol_20y_coverage: {result.get('strict_500_symbol_20y_coverage')}")

    methods = result.get("history_candidate_methods") or []
    if methods:
        print("\nHistory-like methods found:")
        for item in methods:
            print(f"  {item.get('name')}{item.get('signature')}")

    print(f"\nVerdict: {result.get('verdict')}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check whether nsetools can provide 20 years of data for the Nifty 500 universe."
    )
    parser.add_argument("--tickers", default=None, help="Comma-separated ticker override, e.g. RELIANCE.NS,TCS.NS")
    parser.add_argument("--limit", type=int, default=0, help="Limit universe size; default 0 checks all loaded tickers")
    parser.add_argument("--india-universe-csv", default=None, help="Local NSE-style constituent CSV")
    parser.add_argument("--india-universe-url", default=None, help="NSE-style constituent CSV URL")
    parser.add_argument("--india-universe-size", type=int, default=500, help="Target India universe size")
    parser.add_argument("--index-name", default="NIFTY 500", help="Index membership label for loaded constituents")
    parser.add_argument("--lookback-years", type=float, default=20.0, help="Historical lookback target to verify")
    parser.add_argument("--end", default=None, help="Target end date, YYYY-MM-DD. Defaults to today")
    parser.add_argument(
        "--probe-frequency",
        choices=("start_only", "endpoints", "yearly", "quarterly", "monthly", "full"),
        default="quarterly",
        help=(
            "How many bhavcopy dates to probe. full checks every business day and can be very slow; "
            "quarterly is the default feasibility check."
        ),
    )
    parser.add_argument(
        "--probe-lookback-days",
        type=int,
        default=10,
        help="When a probe date is a holiday/weekend/missing file, try prior weekdays within this many days.",
    )
    parser.add_argument("--max-probe-dates", type=int, default=0, help="Cap bhavcopy probe dates; 0 means no cap")
    parser.add_argument("--timeout", type=float, default=20.0, help="HTTP timeout per NSE bhavcopy request")
    parser.add_argument(
        "--no-verify-tls",
        action="store_true",
        help="Disable TLS verification for local environments with broken certifi configuration.",
    )
    parser.add_argument(
        "--quote-sample-size",
        type=int,
        default=25,
        help="Number of universe symbols to probe with get_quote(); set 0 to skip quote calls",
    )
    parser.add_argument("--output-csv", default=None, help="Optional path for symbol coverage CSV")
    parser.add_argument("--quote-output-csv", default=None, help="Optional path for quote sample CSV")
    parser.add_argument("--bhavcopy-output-csv", default=None, help="Optional path for bhavcopy probe CSV")
    parser.add_argument("--output-json", default=None, help="Optional path for JSON summary")
    parser.add_argument(
        "--fail-on-unavailable",
        action="store_true",
        help="Exit non-zero when nsetools cannot support 20-year prices",
    )
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    result = run_check(args)
    print_summary(result)
    if args.fail_on_unavailable and not result.get("can_extract_20y_prices"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
