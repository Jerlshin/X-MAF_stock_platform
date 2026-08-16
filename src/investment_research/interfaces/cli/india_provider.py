"""Operator CLI for the India provider layer.

Subcommands:

``status``   local coverage report; makes no provider calls
``ping``     confirm credentials and base URL
``usage``    read and record the provider's own request accounting
``symbols``  sync the symbol master (``--dry-run`` needs no key)

Every command loads the project environment first, then reads settings from
``os.environ`` — providers never read dotenv files themselves.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from investment_research.platform.settings.india_provider import load_india_data_settings
from investment_research.platform.settings.storage import load_storage_settings
from investment_research.data.ingestion.symbol_sync import (
    DEFAULT_SEARCH_TERMS,
    sync_symbols,
)
from investment_research.data.ingestion.india_acceptance import run_live_acceptance
from investment_research.contracts.coverage import ProviderError
from investment_research.data.acquisition.india.indianapi_client import (
    PROVIDER_NAME,
    IndianApiClient,
)
from investment_research.data.store.engine import build_engine
from investment_research.data.store.repositories.operations import OperationsRepository
from investment_research.platform.environment import load_project_environment
from investment_research.platform.paths import RUNTIME_REPORT_ROOT


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


def _engine():
    return build_engine(load_storage_settings())


def _client(engine=None) -> IndianApiClient:
    from investment_research.data.store.repositories.lineage import RawPayloadRepository

    return IndianApiClient(
        load_india_data_settings(),
        storage=load_storage_settings(),
        raw_payload_repository=RawPayloadRepository(engine) if engine is not None else None,
    )


def _cmd_status(args: argparse.Namespace) -> int:
    settings = load_india_data_settings()
    engine = _engine()
    try:
        report = sync_symbols(engine=engine, client=None, dry_run=True)
        operations = OperationsRepository(engine)
        _emit(
            {
                "provider_enabled": settings.indian_api_enabled,
                "api_key_present": bool(settings.indian_api_key),
                "base_url": settings.indian_api_base_url,
                "database": str(load_storage_settings().sqlite_path),
                "coverage": report.as_dict(),
                "recent_fetches": operations.recent_fetches(PROVIDER_NAME, limit=args.limit),
            }
        )
    finally:
        engine.dispose()
    return 0


def _cmd_ping(_args: argparse.Namespace) -> int:
    engine = _engine()
    client = _client(engine)
    try:
        response = client.ping()
    except ProviderError as exc:
        _emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1
    finally:
        engine.dispose()
    _emit({"ok": True, "status_code": response.status_code, "payload": response.payload})
    return 0


def _cmd_usage(_args: argparse.Namespace) -> int:
    engine = _engine()
    client = _client(engine)
    try:
        response = client.usage()
        payload = response.payload if isinstance(response.payload, dict) else {}
        OperationsRepository(engine).record_usage(
            PROVIDER_NAME,
            usage_total=payload.get("total_requests"),
            endpoint="usage",
            payload=payload,
        )
        _emit(
            {
                "payload": payload,
                "local_used": client.budget.used,
                "local_limit": client.budget.daily_limit,
                "local_remaining": client.budget.remaining(),
            }
        )
    except ProviderError as exc:
        _emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1
    finally:
        engine.dispose()
    return 0


def _cmd_symbols(args: argparse.Namespace) -> int:
    engine = _engine()
    try:
        client = None if args.dry_run else _client(engine)
        terms = tuple(args.search_term) if args.search_term else DEFAULT_SEARCH_TERMS
        report = sync_symbols(
            engine=engine,
            client=client,
            search_terms=terms,
            force=args.force,
            dry_run=args.dry_run,
        )
        _emit(report.as_dict())
        # A skipped run is not a failure; an attempted run that stored nothing is.
        if report.attempted and report.inserted_or_updated == 0 and report.parsed == 0:
            return 1
    finally:
        engine.dispose()
    return 0


def _cmd_acceptance(args: argparse.Namespace) -> int:
    if not args.execute_live:
        _emit({"ok": False, "reason": "acceptance requires --execute-live because it consumes provider quota"})
        return 2
    engine = _engine()
    try:
        report = run_live_acceptance(
            client=_client(engine), engine=engine,
            batch_symbols=args.batch_symbol or ["RELIANCE", "TCS", "INFY"],
            evidence_symbol=args.evidence_symbol,
        )
        output = (
            Path(args.output).expanduser().resolve()
            if args.output else RUNTIME_REPORT_ROOT / f"indianapi_acceptance_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
        _emit({"ok": True, "report": str(output), "usage_delta": report.get("usage_delta")})
        return 0 if all(item.get("status") != "error" for item in report["results"].values()) else 1
    finally:
        engine.dispose()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="investment-research-india-provider")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="local coverage report; no provider calls")
    status.add_argument("--limit", type=int, default=10)
    status.set_defaults(handler=_cmd_status)

    ping = sub.add_parser("ping", help="verify credentials and base URL")
    ping.set_defaults(handler=_cmd_ping)

    usage = sub.add_parser("usage", help="read and record provider request accounting")
    usage.set_defaults(handler=_cmd_usage)

    symbols = sub.add_parser("symbols", help="sync the symbol master")
    symbols.add_argument("--dry-run", action="store_true", help="report coverage without calling the provider")
    symbols.add_argument("--force", action="store_true", help="refresh even when the watermark is fresh")
    symbols.add_argument(
        "--search-term",
        action="append",
        help="override the industry_search sweep terms; repeatable",
    )
    symbols.set_defaults(handler=_cmd_symbols)

    acceptance = sub.add_parser("acceptance", help="bounded, explicit live endpoint/usage probe")
    acceptance.add_argument("--execute-live", action="store_true")
    acceptance.add_argument("--batch-symbol", action="append", default=[])
    acceptance.add_argument("--evidence-symbol", default="RELIANCE")
    acceptance.add_argument("--output")
    acceptance.set_defaults(handler=_cmd_acceptance)
    return parser


def main(argv: list[str] | None = None) -> int:
    load_project_environment()
    args = build_arg_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
