#!/usr/bin/env python3
"""Run focused offline tests or an opt-in live FMP/NSE smoke check.

Examples
--------
Offline unit tests (default, no credentials or network):
    python scripts/test_fmp_pipeline.py

Live provider smoke check:
    python scripts/test_fmp_pipeline.py --live

Live FMP plus official NSE ownership endpoints:
    python scripts/test_fmp_pipeline.py --live --include-nse
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"
for candidate in (str(SOURCE_ROOT), str(PROJECT_ROOT)):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)


FOCUSED_TEST_MODULES = (
    "tests.test_fmp_provider",
    "tests.test_market_data_service",
    "tests.test_ownership_phases",
)


def _tickers(value: str) -> list[str]:
    parsed = [item.strip().upper() for item in value.split(",") if item.strip()]
    if not parsed:
        raise argparse.ArgumentTypeError("at least one ticker is required")
    return parsed


def run_unit_tests() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromNames(FOCUSED_TEST_MODULES)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def _statement_symbol(value: object) -> str:
    if isinstance(value, dict):
        return str(value.get("symbol") or "").strip().upper()
    return str(value or "").strip().upper()


def _fmp_statement_universe(client, tickers: list[str]) -> dict[str, object]:
    """Return the statement-covered Indian symbols visible to this API key."""

    from investment_research.data.acquisition.us.fmp import fmp_symbol_candidates

    try:
        payload = client.get("financial-statement-symbol-list")
    except Exception as exc:
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "meaning": (
                "The API key could not read FMP's authoritative financial-"
                "statement symbol list. Check the subscription entitlement."
            ),
        }
    if not isinstance(payload, list):
        return {
            "ok": False,
            "error": f"Unexpected response type: {type(payload).__name__}",
        }

    all_symbols = sorted(
        {
            symbol
            for symbol in (_statement_symbol(row) for row in payload)
            if symbol
        }
    )
    india_suffixes = (".NS", ".BO", ".NSE", ".BSE")
    india_symbols = [
        symbol for symbol in all_symbols if symbol.endswith(india_suffixes)
    ]
    available = set(all_symbols)
    requested_matches = {
        ticker: [
            candidate
            for candidate in fmp_symbol_candidates(ticker, "INDIA")
            if candidate in available
        ]
        for ticker in tickers
    }
    return {
        "ok": True,
        "total_statement_symbols": len(all_symbols),
        "india_statement_symbol_count": len(india_symbols),
        "india_statement_symbols": india_symbols,
        "requested_matches": requested_matches,
        "meaning": (
            "Only symbols in this list have FMP financial-statement coverage "
            "visible to the configured API key."
        ),
    }


def _fmp_statement_endpoint_status(client, ticker: str) -> dict[str, object]:
    """Probe each endpoint separately so plan errors are not hidden."""

    try:
        resolved_symbol = client.resolve_symbol(ticker, "INDIA")
    except Exception as exc:
        return {
            "resolved_symbol": None,
            "symbol_error": f"{type(exc).__name__}: {exc}",
        }

    endpoint_status: dict[str, object] = {}
    for endpoint in (
        "income-statement",
        "balance-sheet-statement",
        "cash-flow-statement",
    ):
        for period, limit in (("annual", 8), ("quarter", 12)):
            key = f"{endpoint}:{period}"
            try:
                rows = client.statements(
                    endpoint,
                    resolved_symbol,
                    period=period,
                    limit=limit,
                )
                endpoint_status[key] = {
                    "status": "available" if rows else "empty",
                    "rows": len(rows),
                }
            except Exception as exc:
                endpoint_status[key] = {
                    "status": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                }
    return {
        "resolved_symbol": resolved_symbol,
        "statement_endpoints": endpoint_status,
    }


def run_live_check(tickers: list[str], *, include_nse: bool) -> int:
    from investment_research.data.snapshots.fetcher import FundamentalIngestionService
    from investment_research.data.acquisition.us.fmp import (
        FMPStableClient,
        FMPYFinanceClientAdapter,
    )
    from investment_research.data.snapshots.store import SnapshotStore
    from investment_research.data.ownership.india.nse import NseOwnershipFetcher
    from investment_research.data.ownership.store import OwnershipStore
    from investment_research.platform.environment import load_project_environment

    load_project_environment()
    client = FMPStableClient.from_environment()
    if client is None:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": (
                        "Set FMP_API_KEY or FINANCIAL_MODELING_PREP_API_KEY "
                        "before running --live."
                    ),
                },
                indent=2,
            )
        )
        return 2

    statement_universe = _fmp_statement_universe(client, tickers)
    results: dict[str, object] = {
        "fmp_statement_universe": statement_universe,
        "fmp": {},
        "nse": {},
    }
    failed = not bool(statement_universe.get("ok"))
    with tempfile.TemporaryDirectory(prefix="stockstart-provider-check-") as tmpdir:
        snapshot_store = SnapshotStore(str(Path(tmpdir) / "fundamentals.sqlite"))
        ingestion = FundamentalIngestionService(
            store=snapshot_store,
            client=FMPYFinanceClientAdapter(client, "INDIA"),
            enable_screener_fallback=False,
        )
        for ticker in tickers:
            endpoint_probe = _fmp_statement_endpoint_status(client, ticker)
            statement_endpoints = endpoint_probe.get("statement_endpoints") or {}
            annual_available = any(
                key.endswith(":annual")
                and isinstance(value, dict)
                and value.get("status") == "available"
                for key, value in statement_endpoints.items()
            )
            if not annual_available:
                failed = True
                results["fmp"][ticker] = {
                    "ok": False,
                    "error": (
                        "No annual FMP financial-statement endpoint returned "
                        "data for this resolved symbol."
                    ),
                    **endpoint_probe,
                }
                continue
            try:
                snapshot = ingestion.fetch_snapshot(
                    ticker,
                    "INDIA",
                    as_of_date=date.today().isoformat(),
                    persist=False,
                )
                results["fmp"][ticker] = {
                    "ok": True,
                    "resolved_symbol": snapshot.source_freshness.get("provider_symbol"),
                    "currency": snapshot.currency,
                    "fiscal_period_end": snapshot.fiscal_period_end,
                    "annual_revenue_points": sum(
                        value is not None
                        for value in (
                            snapshot.derived_metrics.get("annual_revenue") or {}
                        ).values()
                    ),
                    "quarterly_statement_sets": sum(
                        bool(snapshot.raw_statements.get(name))
                        for name in (
                            "quarterly_income_statement",
                            "quarterly_balance_sheet",
                            "quarterly_cash_flow",
                        )
                    ),
                    "missing_core_fields": snapshot.missing_fields,
                    "data_quality_score": snapshot.data_quality_score,
                }
            except Exception as exc:
                failed = True
                results["fmp"][ticker] = {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    **endpoint_probe,
                }

        if include_nse:
            ownership_store = OwnershipStore(Path(tmpdir) / "ownership.sqlite")
            fetcher = NseOwnershipFetcher(store=ownership_store)
            start = (date.today() - timedelta(days=90)).isoformat()
            try:
                deals = fetcher.fetch_deals()
                results["nse"]["bulk_block_total"] = len(deals)
            except Exception as exc:
                failed = True
                results["nse"]["bulk_block_error"] = f"{type(exc).__name__}: {exc}"
            try:
                insiders = fetcher.fetch_insider_trades(
                    start=start,
                    end=date.today().isoformat(),
                )
                results["nse"]["insider_total"] = len(insiders)
                results["nse"]["insider_by_ticker"] = {
                    ticker: sum(item.ticker == ticker for item in insiders)
                    for ticker in tickers
                }
            except Exception as exc:
                failed = True
                results["nse"]["insider_error"] = f"{type(exc).__name__}: {exc}"
            for ticker in tickers:
                try:
                    rows = fetcher.fetch_shareholding(ticker=ticker)
                    results["nse"].setdefault("shareholding_by_ticker", {})[ticker] = len(
                        rows
                    )
                except Exception as exc:
                    failed = True
                    results["nse"].setdefault("shareholding_errors", {})[ticker] = (
                        f"{type(exc).__name__}: {exc}"
                    )

    results["ok"] = not failed
    print(json.dumps(results, indent=2, default=str))
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Test the yfinance -> FMP fallback and NSE ownership connectors"
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Call live FMP endpoints; default is mocked offline unit tests",
    )
    parser.add_argument(
        "--include-nse",
        action="store_true",
        help="With --live, also call official NSE ownership endpoints",
    )
    parser.add_argument(
        "--tickers",
        type=_tickers,
        default=["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS"],
        help="Comma-separated live-check tickers",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.include_nse and not args.live:
        print("--include-nse requires --live", file=sys.stderr)
        return 2
    return (
        run_live_check(args.tickers, include_nse=args.include_nse)
        if args.live
        else run_unit_tests()
    )


if __name__ == "__main__":
    raise SystemExit(main())
