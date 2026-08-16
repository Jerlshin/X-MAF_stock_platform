"""Idempotent India refresh, backup, retention, and status commands."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from investment_research.platform.settings.india_provider import load_india_data_settings
from investment_research.platform.settings.storage import StorageSettings, load_storage_settings
from investment_research.data.ingestion.india_coordinator import IndiaIngestionCoordinator
from investment_research.data.ingestion.india_pipeline import (
    build_arg_parser as build_official_pipeline_parser,
    ensure_database_schema,
    run_pipeline as run_official_pipeline,
)
from investment_research.data.acquisition.india.indianapi_client import IndianApiClient, PROVIDER_NAME
from investment_research.data.store.engine import build_engine, session_scope
from investment_research.data.store.models import PriceBar, RawPayload, Symbol
from investment_research.data.store.repositories import OperationsRepository, RawPayloadRepository
from investment_research.platform.environment import load_project_environment
from investment_research.platform.paths import CACHE_ROOT, INDIA_DATASETS_ROOT


SCHEDULED_BASE_REQUIREMENTS = frozenset({
    "screener_quotes", "regime_indices", "regime_macro", "market_movers",
})
POST_CLOSE_REQUIREMENTS = frozenset({
    *SCHEDULED_BASE_REQUIREMENTS,
    "daily_bars", "company_evidence", "transcripts",
})


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


def backup_sqlite(settings: StorageSettings, destination: str | Path | None = None) -> Path:
    if settings.sqlite_path is None:
        raise ValueError("SQLite backup is unavailable for a non-SQLite database")
    source = Path(settings.sqlite_path).resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    target = (
        Path(destination).expanduser().resolve()
        if destination is not None
        else (CACHE_ROOT.parent / "backups" / f"india_ingestion_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.sqlite").resolve()
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    if target == source:
        raise ValueError("backup destination must differ from the live database")
    with sqlite3.connect(source) as source_db, sqlite3.connect(target) as target_db:
        source_db.backup(target_db)
    return target


def restore_sqlite(
    settings: StorageSettings,
    source: str | Path,
    *,
    destination: str | Path | None = None,
) -> Path:
    """Restore with SQLite's online-backup API; callers must stop the writer."""

    backup = Path(source).expanduser().resolve()
    if not backup.exists() or not backup.is_file():
        raise FileNotFoundError(backup)
    if destination is None:
        if settings.sqlite_path is None:
            raise ValueError("SQLite restore is unavailable for a non-SQLite database")
        target = Path(settings.sqlite_path).resolve()
    else:
        target = Path(destination).expanduser().resolve()
    if backup == target:
        raise ValueError("restore source and destination must differ")
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(backup) as source_db, sqlite3.connect(target) as target_db:
        integrity = source_db.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).lower() != "ok":
            raise RuntimeError("backup failed SQLite integrity_check")
        source_db.backup(target_db)
    return target


def enforce_raw_retention(
    *,
    engine,
    settings: StorageSettings,
    ttl_days: int,
    dry_run: bool = False,
) -> dict[str, Any]:
    if ttl_days < 1:
        raise ValueError("ttl_days must be positive")
    root = Path(settings.raw_payload_root).resolve()
    cutoff = datetime.now(timezone.utc) - timedelta(days=ttl_days)
    deleted_files = deleted_rows = 0
    candidates: list[tuple[str, Path]] = []
    with session_scope(engine) as session:
        for row in session.scalars(select(RawPayload).where(RawPayload.fetched_at < cutoff)):
            path = Path(row.response_path).resolve()
            if path.is_relative_to(root):
                candidates.append((row.id, path))
        if not dry_run:
            for identifier, path in candidates:
                if path.exists() and path.is_file():
                    path.unlink()
                    deleted_files += 1
                row = session.get(RawPayload, identifier)
                if row is not None:
                    session.delete(row)
                    deleted_rows += 1
    return {
        "dry_run": dry_run, "cutoff": cutoff.isoformat(), "candidates": len(candidates),
        "deleted_files": deleted_files, "deleted_rows": deleted_rows,
    }


def repair_sec_only_price_quality(*, engine, dry_run: bool = False) -> dict[str, Any]:
    """Mark legacy sec-only OHLC rows as accepted lower-precedence gaps."""

    candidates = changed = 0
    with session_scope(engine) as session:
        rows = session.scalars(select(PriceBar).where(PriceBar.source == "sec_bhavdata"))
        for row in rows:
            flags = set(row.quality_flags or ())
            needs_change = row.ohlc_source_rank > 80 or "PRIMARY_BHAVCOPY_OHLC_MISSING" not in flags
            if not needs_change: continue
            candidates += 1
            if not dry_run:
                row.ohlc_source_rank = min(int(row.ohlc_source_rank), 80)
                flags.add("PRIMARY_BHAVCOPY_OHLC_MISSING")
                row.quality_flags = sorted(flags)
                changed += 1
    if changed:
        OperationsRepository(engine).record_quality(
            dataset="price_bars", invariant="primary_bhavcopy_ohlc_present",
            severity="warning", decision="accept_with_flag",
            details={"rows": changed, "source": "sec_bhavdata", "repair": "legacy_rows"},
        )
    return {"dry_run": dry_run, "candidates": candidates, "changed": changed}


IST = ZoneInfo("Asia/Kolkata")


def _symbols(engine, requested: list[str], *, all_symbols: bool = False) -> list[str]:
    if requested:
        return list(dict.fromkeys(value.strip().upper().removesuffix(".NS") for value in requested))
    if not all_symbols:
        raise ValueError("provide at least one --symbol or explicitly pass --all-symbols")
    with session_scope(engine) as session:
        return list(session.scalars(select(Symbol.symbol).where(Symbol.is_active.is_(True)).order_by(Symbol.symbol)))


def _run_official_close(args: argparse.Namespace) -> dict[str, Any]:
    session_date = date.fromisoformat(args.session_date) if args.session_date else datetime.now(IST).date()
    pipeline_args = build_official_pipeline_parser().parse_args([
        "--start", session_date.isoformat(), "--end", session_date.isoformat(),
        "--workers", str(args.official_workers),
        "--max-missing-percent", str(args.official_max_missing_percent),
        "--no-membership",
    ])
    return run_official_pipeline(pipeline_args)


def _coordinator(engine, *, include_indianapi: bool = True) -> IndiaIngestionCoordinator:
    settings = load_india_data_settings()
    client = IndianApiClient(
        settings,
        storage=load_storage_settings(),
        raw_payload_repository=RawPayloadRepository(engine),
    ) if include_indianapi and settings.indian_api_available else None
    return IndiaIngestionCoordinator(engine=engine, client=client, settings=settings)


def _run_refresh(args: argparse.Namespace, *, post_close: bool) -> int:
    official_result: dict[str, Any] | None = None
    official_error = ""
    if post_close and not args.skip_official:
        try:
            official_result = _run_official_close(args)
        except Exception as exc:
            official_error = f"{type(exc).__name__}: {exc}"
    engine = build_engine(load_storage_settings())
    try:
        ensure_database_schema(engine)
        symbols = _symbols(engine, args.symbol, all_symbols=args.all_symbols)
        requirements = set(POST_CLOSE_REQUIREMENTS if post_close else SCHEDULED_BASE_REQUIREMENTS)
        coordinator = _coordinator(engine)
        refresh_at = datetime.now(timezone.utc)
        report = coordinator.ensure_coverage(
            symbols, refresh_at, "long_term", requirements, True,
        )
        if post_close and coordinator.settings.supplementary_exa_enabled:
            try:
                from investment_research.data.ingestion.india_web_evidence import (
                    IndiaWebEvidenceIngestor,
                )

                statuses = IndiaWebEvidenceIngestor(
                    repository=coordinator.evidence,
                ).refresh(
                    symbols,
                    as_of=refresh_at,
                    lookback_days=coordinator.settings.supplementary_exa_lookback_days,
                )
                report.supplementary_sources["exa"] = {
                    "status": "completed",
                    "tickers": {
                        ticker: status.as_dict() for ticker, status in sorted(statuses.items())
                    },
                }
            except Exception as exc:
                report.supplementary_sources["exa"] = {
                    "status": "error",
                    "reason": f"{type(exc).__name__}: {exc}",
                }
        payload = report.as_dict()
        if post_close:
            payload["official_close"] = official_result or {"status": "error", "reason": official_error}
        _emit(payload)
        return 0 if all(status.ok for status in report.statuses.values()) and not official_error else 1
    finally:
        engine.dispose()


def _cmd_intraday(args: argparse.Namespace) -> int:
    return _run_refresh(args, post_close=False)


def _cmd_post_close(args: argparse.Namespace) -> int:
    return _run_refresh(args, post_close=True)


def _cmd_regime_refresh(_args: argparse.Namespace) -> int:
    """Refresh only market-wide NSE index and RBI macro resources."""

    engine = build_engine(load_storage_settings())
    try:
        ensure_database_schema(engine)
        # This command intentionally targets the authoritative completed-index
        # and macro paths. IndianAPI /indices is only an optional live snapshot.
        report = _coordinator(engine, include_indianapi=False).ensure_coverage(
            [],
            datetime.now(timezone.utc),
            "long_term",
            {"regime_indices", "regime_macro"},
            True,
        )
        _emit(report.as_dict())
        return 0 if report.complete else 1
    finally:
        engine.dispose()


def _cmd_peer_refresh(args: argparse.Namespace) -> int:
    """Refresh and materialize the supported Nifty 500 peer universe."""

    from investment_research.analysis.fundamental.peer_universe import (
        _india_membership_tickers,
        materialize_india_peer_snapshots,
    )
    from investment_research.platform.settings.runtime import DEFAULT_DB_PATH

    as_of_date = date.fromisoformat(args.as_of_date)
    today = datetime.now(IST).date()
    if args.execute_live and as_of_date != today:
        raise ValueError("live peer refresh is allowed only for today's decision boundary")
    tickers = _india_membership_tickers(
        args.membership_path,
        as_of_date=as_of_date.isoformat(),
    )
    if args.limit is not None:
        tickers = tickers[: args.limit]

    refresh_payload: dict[str, Any] = {
        "executed": False,
        "provider_calls": 0,
        "reason": "cache-only validation; pass --execute-live to refresh fundamentals",
    }
    if args.execute_live:
        engine = build_engine(load_storage_settings())
        try:
            ensure_database_schema(engine)
            coordinator = _coordinator(engine)
            planned_provider_calls = coordinator.pending_company_refreshes(tickers)
            report = coordinator.ensure_coverage(
                tickers,
                datetime.now(timezone.utc),
                "long_term",
                {"fundamentals"},
                True,
                core_fundamentals_only=True,
            )
            remaining_provider_calls = coordinator.pending_company_refreshes(tickers)
            refresh_payload = {
                "executed": True,
                "provider_calls": report.provider_calls,
                "planned_provider_calls": planned_provider_calls,
                "remaining_provider_calls": remaining_provider_calls,
                "refresh_permitted": report.refresh_permitted,
                "skipped_reason": report.skipped_reason,
                "complete": report.complete,
                "checkpointed": bool(report.quality_flags.get("budget")),
                "records_preserved": True,
                "budget": list(report.quality_flags.get("budget", ())),
                "warnings": list(report.quality_flags.get("parser_warnings", ())),
            }
        finally:
            engine.dispose()

    coverage = materialize_india_peer_snapshots(
        db_path=args.snapshot_db or DEFAULT_DB_PATH,
        as_of_date=as_of_date.isoformat(),
        tickers=tickers,
        membership_path=args.membership_path,
    )
    coverage_payload = coverage.to_dict()
    if not args.include_ticker_status:
        coverage_payload.pop("ticker_status", None)
    _emit({"refresh": refresh_payload, "coverage": coverage_payload})
    return 0 if coverage.passed else 1


def _cmd_status(args: argparse.Namespace) -> int:
    engine = build_engine(load_storage_settings())
    try:
        ensure_database_schema(engine)
        operations = OperationsRepository(engine)
        providers = (PROVIDER_NAME, "nse_indices", "rbi_dbie", "exa")
        _emit({
            "provider": PROVIDER_NAME,
            "recent_fetches": operations.recent_fetches(PROVIDER_NAME, limit=args.limit),
            "usage": operations.latest_usage(PROVIDER_NAME),
            "sources": {
                provider: operations.recent_fetches(provider, limit=args.limit)
                for provider in providers
            },
        })
        return 0
    finally:
        engine.dispose()


def _cmd_backup(args: argparse.Namespace) -> int:
    target = backup_sqlite(load_storage_settings(), args.destination)
    _emit({"backup": str(target), "bytes": target.stat().st_size})
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    if not args.force:
        raise ValueError("restore requires --force after stopping the ingestion writer")
    target = restore_sqlite(
        load_storage_settings(), args.source, destination=args.destination,
    )
    _emit({"restored": str(target), "bytes": target.stat().st_size})
    return 0


def _cmd_retention(args: argparse.Namespace) -> int:
    storage = load_storage_settings()
    engine = build_engine(storage)
    try:
        ensure_database_schema(engine)
        settings = load_india_data_settings()
        _emit(enforce_raw_retention(
            engine=engine, settings=storage,
            ttl_days=args.ttl_days or settings.raw_payload_ttl_days,
            dry_run=args.dry_run,
        ))
        return 0
    finally:
        engine.dispose()


def _cmd_repair_price_quality(args: argparse.Namespace) -> int:
    engine = build_engine(load_storage_settings())
    try:
        ensure_database_schema(engine)
        _emit(repair_sec_only_price_quality(engine=engine, dry_run=args.dry_run))
        return 0
    finally:
        engine.dispose()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="investment-research-india-ops")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, handler in (("intraday", _cmd_intraday), ("post-close", _cmd_post_close)):
        command = sub.add_parser(name)
        command.add_argument("--symbol", action="append", default=[], help="Limit refresh; repeatable")
        command.add_argument("--all-symbols", action="store_true", help="Explicitly refresh every active symbol")
        if name == "post-close":
            command.add_argument("--session-date", help="Official NSE session date (YYYY-MM-DD); defaults to today in IST")
            command.add_argument("--skip-official", action="store_true", help="Skip the official NSE daily import")
            command.add_argument("--official-workers", type=int, default=2)
            command.add_argument("--official-max-missing-percent", type=float, default=0.0)
        command.set_defaults(handler=handler)
    status = sub.add_parser("status")
    status.add_argument("--limit", type=int, default=25)
    status.set_defaults(handler=_cmd_status)
    regime_refresh = sub.add_parser(
        "regime-refresh",
        help="Refresh official NSE NIFTY/VIX history and RBI/DBIE macro data only",
    )
    regime_refresh.set_defaults(handler=_cmd_regime_refresh)
    peer_refresh = sub.add_parser(
        "peer-refresh",
        help="Refresh and materialize the current Nifty 500 fundamental peer cache",
    )
    peer_refresh.add_argument("--as-of-date", default=date.today().isoformat())
    peer_refresh.add_argument(
        "--membership-path",
        default=str(INDIA_DATASETS_ROOT / "bhavcopy_stores" / "pit_membership.parquet"),
    )
    peer_refresh.add_argument("--snapshot-db")
    peer_refresh.add_argument("--limit", type=int)
    peer_refresh.add_argument(
        "--execute-live",
        action="store_true",
        help="Acknowledge provider calls for the supported peer universe",
    )
    peer_refresh.add_argument("--include-ticker-status", action="store_true")
    peer_refresh.set_defaults(handler=_cmd_peer_refresh)
    backup = sub.add_parser("backup")
    backup.add_argument("--destination")
    backup.set_defaults(handler=_cmd_backup)
    restore = sub.add_parser("restore")
    restore.add_argument("--source", required=True)
    restore.add_argument("--destination")
    restore.add_argument("--force", action="store_true")
    restore.set_defaults(handler=_cmd_restore)
    retention = sub.add_parser("retention")
    retention.add_argument("--ttl-days", type=int)
    retention.add_argument("--dry-run", action="store_true")
    retention.set_defaults(handler=_cmd_retention)
    repair = sub.add_parser("repair-price-quality")
    repair.add_argument("--dry-run", action="store_true")
    repair.set_defaults(handler=_cmd_repair_price_quality)
    return parser


def main(argv: list[str] | None = None) -> int:
    load_project_environment()
    args = build_arg_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    sys.exit(main())
