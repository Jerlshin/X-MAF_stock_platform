"""Operator CLI for aliases, bounded EXA fetches, coverage, and costs."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from investment_research.data.reference.aliases import CompanyAliasStore, build_default_aliases
from investment_research.data.evidence.store import DEFAULT_NEWS_DB_PATH, NewsBudgetLedger, NewsStore
from investment_research.data.acquisition.feeds.feeders.exa import ExaNewsFeeder
from investment_research.contracts.evidence import IngestionRequest


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="investment-research-news",
        description="Manage persistent EXA narrative ingestion (never quantitative factors).",
    )
    parser.add_argument("--db", default=str(DEFAULT_NEWS_DB_PATH), help="News SQLite path.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    aliases = subparsers.add_parser("aliases", help="Manage company aliases.")
    alias_commands = aliases.add_subparsers(dest="alias_command", required=True)
    build = alias_commands.add_parser("build", help="Build NSE, US, and operator aliases.")
    build.add_argument("--nse-csv", help="Authorized/current NSE constituent CSV override.")
    build.add_argument("--operator-csv", help="Optional operator alias CSV.")
    build.add_argument("--target-size", type=int, default=500)

    fetch = subparsers.add_parser("fetch", help="Run the bounded daily query plan.")
    fetch.add_argument("tickers", nargs="+", help="Ticker symbols; no custom prompts are accepted.")
    fetch.add_argument("--lookback-days", type=int, default=7, choices=range(1, 31), metavar="1-30")
    fetch.add_argument("--daily-budget-usd", type=float, help="Override EXA daily cap for this process.")

    subparsers.add_parser("status", help="Show aliases, coverage, and daily KPIs.")
    subparsers.add_parser("costs", help="Show UTC-day budget and cost reconciliation.")
    return parser


def _json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


def _normalize_ticker(value: str) -> str:
    ticker = str(value or "").strip().upper()
    if not ticker:
        raise ValueError("ticker must not be empty")
    return ticker


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    db_path = Path(args.db).expanduser()
    try:
        store = NewsStore(db_path)
        alias_store = CompanyAliasStore(db_path)
        ledger = NewsBudgetLedger(
            db_path,
            daily_budget_usd=getattr(args, "daily_budget_usd", None),
        )

        if args.command == "aliases" and args.alias_command == "build":
            if args.target_size < 1:
                raise ValueError("--target-size must be positive")
            payload = build_default_aliases(
                alias_store,
                india_universe_csv=args.nse_csv,
                operator_csv=args.operator_csv,
                target_size=args.target_size,
            )
            _json({"status": "ok", "database": str(db_path.resolve()), "aliases": payload})
            return 0

        if args.command == "fetch":
            feeder = ExaNewsFeeder(
                db_path=db_path,
                store=store,
                alias_store=alias_store,
                budget_ledger=ledger,
                daily_budget_usd=args.daily_budget_usd,
            )
            outcomes: dict[str, Any] = {}
            exit_code = 0
            for raw_ticker in args.tickers:
                ticker = _normalize_ticker(raw_ticker)
                signals = feeder.safe_fetch(
                    IngestionRequest(ticker=ticker, lookback_days=args.lookback_days)
                )
                status = dict(getattr(feeder, "last_fetch_status", {}))
                outcomes[ticker] = {
                    "status": status,
                    "articles": [
                        {
                            "published_at": signal.published_at.isoformat(),
                            "title": signal.title,
                            "canonical_url": signal.canonical_url,
                        }
                        for signal in signals
                    ],
                }
                if status.get("status") == "error":
                    exit_code = 1
            _json({"status": "ok" if exit_code == 0 else "partial_error", "tickers": outcomes})
            return exit_code

        if args.command == "status":
            _json(
                {
                    "status": "ok",
                    "database": str(db_path.resolve()),
                    "aliases": alias_store.statistics(),
                    "coverage": store.coverage_status(),
                    "kpis": store.fetch_kpis(utc_day=datetime.now(timezone.utc).date()),
                    "budget": ledger.status(),
                }
            )
            return 0

        if args.command == "costs":
            _json(
                {
                    "status": "ok",
                    "budget": ledger.status(),
                    "kpis": store.fetch_kpis(utc_day=datetime.now(timezone.utc).date()),
                }
            )
            return 0
    except Exception as exc:
        _json({"status": "error", "error": f"{type(exc).__name__}: {exc}"})
        return 1
    parser.error("unsupported command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
