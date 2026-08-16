"""Command-line ingestion entrypoint for the ownership/flow store."""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
from pathlib import Path

from investment_research.data.ownership.discovery import ExaFilingLocator
from investment_research.data.ownership.india.nse import NseOwnershipFetcher
from investment_research.data.ownership.store import OwnershipStore
from investment_research.data.ownership.us.sec_edgar import SecOwnershipFetcher
from investment_research.platform.paths import CACHE_ROOT


DEFAULT_DB = CACHE_ROOT / "ownership_live.sqlite"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ingest point-in-time ownership and flow records")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Ownership SQLite path")
    subparsers = parser.add_subparsers(dest="command", required=True)

    deals = subparsers.add_parser("nse-deals", help="Fetch current NSE bulk/block deals")
    deals.add_argument("--ticker", default="", help="Optional NSE ticker filter")

    shareholding = subparsers.add_parser("nse-shareholding", help="Fetch NSE quarterly shareholding summaries")
    shareholding.add_argument("--ticker", required=True)
    shareholding.add_argument("--index", choices=("equities", "sme"), default="equities")

    insider = subparsers.add_parser(
        "nse-insider",
        help="Fetch NSE Regulation 7(2) insider transactions",
    )
    insider.add_argument("--ticker", required=True)
    insider.add_argument(
        "--since",
        default=(date.today() - timedelta(days=90)).isoformat(),
    )
    insider.add_argument("--until", default=date.today().isoformat())
    insider.add_argument("--index", choices=("equities", "sme"), default="equities")

    form4 = subparsers.add_parser("sec-form4", help="Fetch SEC Form 4 records")
    form4.add_argument("--ticker", required=True)
    form4.add_argument("--cik", required=True)
    form4.add_argument("--since", default=date.today().replace(month=1, day=1).isoformat())

    locate = subparsers.add_parser("locate", help="Locate an official filing through bounded EXA search")
    locate.add_argument("--ticker", required=True)
    locate.add_argument("--market", choices=("US", "INDIA"), required=True)
    locate.add_argument("--filing-type", required=True)
    locate.add_argument("--lookback-days", type=int, default=180)

    status = subparsers.add_parser("status", help="Show point-in-time ownership database coverage")
    status.add_argument("--as-of", default=date.today().isoformat())
    status.add_argument(
        "--tickers",
        default="",
        help="Optional comma-separated ticker list for per-ticker coverage",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    from investment_research.platform.environment import load_project_environment

    load_project_environment()
    args = build_parser().parse_args(argv)
    try:
        if args.command == "locate":
            records = ExaFilingLocator().locate(
                ticker=args.ticker,
                market=args.market,
                filing_type=args.filing_type,
                lookback_days=args.lookback_days,
            )
            print(json.dumps([record.__dict__ for record in records], indent=2, default=str))
            return 0

        store = OwnershipStore(Path(args.db))
        if args.command == "status":
            tickers = [item.strip() for item in args.tickers.split(",") if item.strip()]
            print(json.dumps(store.coverage_status(args.as_of, tickers=tickers), indent=2, default=str))
            return 0
        if args.command == "nse-deals":
            records = NseOwnershipFetcher(store=store).fetch_deals(ticker=args.ticker or None)
        elif args.command == "nse-shareholding":
            records = NseOwnershipFetcher(store=store).fetch_shareholding(
                ticker=args.ticker,
                index=args.index,
            )
        elif args.command == "nse-insider":
            records = NseOwnershipFetcher(store=store).fetch_insider_trades(
                ticker=args.ticker,
                start=args.since,
                end=args.until,
                index=args.index,
            )
        elif args.command == "sec-form4":
            records = SecOwnershipFetcher(store=store).fetch_form4(
                cik=args.cik,
                ticker=args.ticker,
                since=args.since,
            )
        else:  # pragma: no cover - argparse prevents this branch
            raise ValueError(f"Unsupported command: {args.command}")
        print(json.dumps({"stored": len(records), "db": str(Path(args.db).resolve())}, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, indent=2))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
