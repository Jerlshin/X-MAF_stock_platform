"""One-command, verified, checkpointed bootstrap for official India market data."""

from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect

from investment_research.platform.settings.storage import load_storage_settings
from investment_research.data.fundamental.build_india_price_store import (
    parse_status,
    stage_benchmark,
    stage_finalize,
    stage_parse,
)
from investment_research.data.fundamental.download_india_nse_data import (
    _build_targets,
    build_arg_parser as build_download_arg_parser,
    run as run_download,
)
from investment_research.data.ingestion.bhavcopy_importer import (
    file_fingerprint,
    import_bhavcopy_price_store,
    verify_database_import,
    verify_price_store,
)
from investment_research.data.store.base import Base
from investment_research.data.store.engine import build_engine
from investment_research.data.store import models as _models  # noqa: F401
from investment_research.platform.paths import CACHE_ROOT, INDIA_DATASETS_ROOT, WORKTREE_ROOT


PIPELINE_VERSION = 1
PRODUCT_START_DATES = {
    # NSE's security-wise full bhavdata publication begins here. Earlier
    # ranges must not be judged against a product that did not yet exist.
    "sec_bhavdata": date(2019, 8, 23),
}
STAGES = (
    "database",
    "download",
    "parse",
    "finalize",
    "benchmark",
    "membership",
    "database_import",
    "final_verification",
    "cleanup",
)


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True, default=str), encoding="utf-8")
    temporary.replace(path)


def _inventory(paths: list[Path]) -> dict[str, Any]:
    existing = [path for path in paths if path.exists()]
    return {
        "files": len(existing),
        "bytes": sum(path.stat().st_size for path in existing),
        "latest_mtime_ns": max((path.stat().st_mtime_ns for path in existing), default=0),
    }


def _fingerprint_matches(path: Path, expected: dict[str, Any]) -> bool:
    return path.exists() and file_fingerprint(path) == expected


def _validated_cleanup_root(root: Path) -> Path:
    resolved = root.resolve()
    unsafe = {
        Path(resolved.anchor),
        Path.home().resolve(),
        WORKTREE_ROOT.resolve(),
        WORKTREE_ROOT.parent.resolve(),
    }
    if resolved in unsafe:
        raise RuntimeError(f"refusing to use broad cleanup root: {resolved}")
    return resolved


def _cleanup_candidates(
    download_args: argparse.Namespace,
    raw_dir: Path,
    store_dir: Path,
) -> list[Path]:
    """Return only reconstructible files owned by this pipeline run."""

    _validated_cleanup_root(raw_dir)
    _validated_cleanup_root(store_dir)
    start = date.fromisoformat(download_args.start)
    end = date.fromisoformat(download_args.end)
    paths = {
        target.output_path
        for target in _build_targets(download_args, start, end, raw_dir)
    }
    paths.update(
        {
            raw_dir / "download_manifest.json",
            store_dir / "_parse_manifest.json",
        }
    )
    if not download_args.skip_index_close:
        paths.add(raw_dir / "benchmark_levels.csv")
    if download_args.bootstrap_current_membership:
        paths.add(raw_dir / "pit_membership_BOOTSTRAP_CURRENT_ONLY.csv")
    paths.update(store_dir.joinpath("_shards").glob("shard_*.parquet"))
    paths.update(raw_dir.rglob("*.tmp"))
    paths.update(store_dir.rglob("*.tmp"))
    return sorted(paths, key=lambda path: str(path))


def _remove_cleanup_candidates(
    paths: list[Path],
    *,
    allowed_roots: tuple[Path, ...],
) -> int:
    removed = 0
    resolved_roots = tuple(_validated_cleanup_root(root) for root in allowed_roots)
    for path in paths:
        if not path.exists() and not path.is_symlink():
            continue
        resolved = path.resolve()
        if not any(resolved.is_relative_to(root) for root in resolved_roots):
            raise RuntimeError(f"refusing to clean path outside pipeline directories: {path}")
        if path.is_dir() and not path.is_symlink():
            raise RuntimeError(f"refusing to unlink cleanup directory as a file: {path}")
        path.unlink()
        removed += 1
    return removed


def _remove_empty_pipeline_directories(raw_dir: Path, store_dir: Path) -> None:
    for directory in (
        store_dir / "_shards",
        raw_dir / "current",
        raw_dir / "raw_bhavcopy",
        raw_dir / "raw_sec_bhavdata",
        raw_dir / "raw_index_close",
    ):
        try:
            directory.rmdir()
        except FileNotFoundError:
            continue
        except OSError:
            # The directory contains data outside this run's explicit cleanup
            # target set, so preserve it.
            continue


class Checkpoint:
    def __init__(self, path: Path, configuration: dict[str, Any]) -> None:
        self.path = path
        canonical = json.dumps(
            {"pipeline_version": PIPELINE_VERSION, "configuration": configuration},
            sort_keys=True,
            separators=(",", ":"),
        )
        self.signature = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if path.exists():
            self.state = json.loads(path.read_text(encoding="utf-8"))
            if self.state.get("configuration_signature") != self.signature:
                raise RuntimeError(
                    f"Checkpoint configuration differs from this run: {path}. "
                    "Use a different --checkpoint-path or the original options."
                )
        else:
            self.state = {
                "pipeline_version": PIPELINE_VERSION,
                "configuration": configuration,
                "configuration_signature": self.signature,
                "created_at": utc_iso(),
                "updated_at": utc_iso(),
                "stages": {name: {"status": "pending", "details": {}} for name in STAGES},
            }

    def save(self) -> None:
        self.state["updated_at"] = utc_iso()
        _atomic_json(self.path, self.state)

    def stage(self, name: str) -> dict[str, Any]:
        return self.state["stages"].setdefault(name, {"status": "pending", "details": {}})

    def update_running(self, name: str, details: dict[str, Any]) -> None:
        stage = self.stage(name)
        stage["status"] = "running"
        stage.setdefault("details", {}).update(details)
        stage["updated_at"] = utc_iso()
        self.save()

    def reset_from(self, name: str) -> None:
        start = STAGES.index(name)
        for stage_name in STAGES[start:]:
            self.state["stages"][stage_name] = {"status": "pending", "details": {}}
        self.save()

    def skip(self, name: str, reason: str) -> None:
        self.state["stages"][name] = {
            "status": "skipped",
            "details": {"reason": reason},
            "completed_at": utc_iso(),
        }
        self.save()

    def run_stage(
        self,
        name: str,
        action: Callable[[], dict[str, Any]],
        verify: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        stage = self.stage(name)
        if stage.get("status") == "completed":
            try:
                verified = verify()
            except Exception as exc:
                print(f"[{name}] saved checkpoint failed verification; rerunning: {exc}", flush=True)
                stage["status"] = "pending"
                stage["verification_error"] = str(exc)
                self.save()
            else:
                print(f"[{name}] verified checkpoint; skipping", flush=True)
                return verified

        stage = self.stage(name)
        stage["status"] = "running"
        stage["started_at"] = utc_iso()
        stage.setdefault("details", {})
        self.save()
        print(f"[{name}] starting", flush=True)
        try:
            details = action()
            verified = verify()
        except KeyboardInterrupt:
            stage = self.stage(name)
            stage["status"] = "interrupted"
            stage["interrupted_at"] = utc_iso()
            self.save()
            print(f"[{name}] interrupted; checkpoint preserved", flush=True)
            raise
        except Exception as exc:
            stage = self.stage(name)
            stage["status"] = "failed"
            stage["failed_at"] = utc_iso()
            stage["error"] = f"{type(exc).__name__}: {exc}"
            self.save()
            raise
        stage = self.stage(name)
        stage["status"] = "completed"
        stage["completed_at"] = utc_iso()
        stage["details"] = {**stage.get("details", {}), **details, "verification": verified}
        stage.pop("error", None)
        self.save()
        print(f"[{name}] completed and verified", flush=True)
        return verified


def _schema_difference(engine: Engine) -> dict[str, Any]:
    inspector = inspect(engine)
    expected = {name: set(table.columns.keys()) for name, table in Base.metadata.tables.items()}
    actual = {
        name: {column["name"] for column in inspector.get_columns(name)}
        for name in inspector.get_table_names()
        if name != "alembic_version"
    }
    return {
        "missing_tables": sorted(set(expected) - set(actual)),
        "extra_tables": sorted(set(actual) - set(expected)),
        "column_mismatches": {
            name: {
                "missing": sorted(expected[name] - actual[name]),
                "extra": sorted(actual[name] - expected[name]),
            }
            for name in sorted(set(expected) & set(actual))
            if expected[name] != actual[name]
        },
    }


def _alembic_configuration(*, database_url: str | None = None) -> tuple[Config, str]:
    configuration = Config(str(WORKTREE_ROOT / "alembic.ini"))
    # Alembic otherwise resolves ``script_location`` relative to the caller's
    # current working directory.  A one-command pipeline must remain portable
    # when it is launched from outside the repository root.
    configuration.set_main_option(
        "script_location",
        str(WORKTREE_ROOT / "src/investment_research/data/store/migrations"),
    )
    if database_url:
        # The caller may pass an explicitly configured engine (including a
        # temporary/test database).  Keep Alembic on that exact database even
        # when another STOCKSTART_DB_URL is present in the process environment.
        configuration.attributes["database_url"] = database_url
    head = ScriptDirectory.from_config(configuration).get_current_head()
    if not head:
        raise RuntimeError("Alembic has no migration head")
    return configuration, head


def _database_revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def ensure_database_schema(engine: Engine) -> dict[str, Any]:
    configuration, head = _alembic_configuration(
        database_url=engine.url.render_as_string(hide_password=False)
    )
    revision = _database_revision(engine)
    difference = _schema_difference(engine)
    expected_tables = set(Base.metadata.tables)
    actual_tables = set(inspect(engine).get_table_names()) - {"alembic_version"}

    if revision is None:
        if not actual_tables:
            command.upgrade(configuration, "head")
        elif actual_tables == expected_tables and not any(difference.values()):
            # A schema created through Base.metadata is safe to stamp only after
            # exact table/column parity has been proven.
            command.stamp(configuration, head)
        else:
            raise RuntimeError(f"Unversioned database schema does not match the baseline: {difference}")
    elif revision != head:
        command.upgrade(configuration, "head")
    return verify_database_schema(engine)


def verify_database_schema(engine: Engine) -> dict[str, Any]:
    _, head = _alembic_configuration()
    revision = _database_revision(engine)
    difference = _schema_difference(engine)
    if revision != head:
        raise RuntimeError(f"database revision is {revision!r}; expected {head!r}")
    if any(difference.values()):
        raise RuntimeError(f"database schema differs from models: {difference}")
    with engine.connect() as connection:
        foreign_keys = connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() if engine.dialect.name == "sqlite" else 1
        journal_mode = connection.exec_driver_sql("PRAGMA journal_mode").scalar_one() if engine.dialect.name == "sqlite" else "n/a"
    if engine.dialect.name == "sqlite" and int(foreign_keys) != 1:
        raise RuntimeError("SQLite foreign key enforcement is disabled")
    return {"revision": revision, "tables": len(Base.metadata.tables), "journal_mode": journal_mode}


def _download_arguments(args: argparse.Namespace, raw_dir: Path) -> argparse.Namespace:
    resolved = build_download_arg_parser().parse_args([])
    resolved.start = args.start
    resolved.end = args.end
    resolved.lookback_years = args.lookback_years
    resolved.output_dir = str(raw_dir)
    resolved.workers = args.workers
    resolved.timeout = args.timeout
    resolved.retries = args.retries
    resolved.sleep_seconds = args.sleep_seconds
    resolved.progress_every = args.progress_every
    resolved.quiet = False
    resolved.force = args.force_download
    resolved.no_verify_tls = args.no_verify_tls
    resolved.skip_bhavcopy = False
    resolved.skip_sec_bhavdata = args.skip_sec_bhavdata
    resolved.skip_index_close = args.skip_index_close
    resolved.skip_current_membership = args.no_membership
    resolved.bootstrap_current_membership = not args.no_membership
    resolved.prepare_stores = False
    return resolved


def verify_download_stage(
    download_args: argparse.Namespace,
    raw_dir: Path,
    *,
    max_missing_percent: float,
) -> dict[str, Any]:
    start = date.fromisoformat(download_args.start)
    end = date.fromisoformat(download_args.end)
    targets = _build_targets(download_args, start, end, raw_dir)
    per_kind: dict[str, dict[str, int]] = {}
    present_paths: list[Path] = []
    invalid: list[str] = []
    valid_paths: set[Path] = set()
    official_sessions: set[date] = set()
    for target in targets:
        if not target.output_path.exists() or target.output_path.stat().st_size < 1:
            continue
        valid = True
        if target.validate_as == "zip":
            valid = zipfile.is_zipfile(target.output_path)
        else:
            with target.output_path.open("rb") as handle:
                prefix = handle.read(256).lower()
            valid = bool(prefix) and b"<html" not in prefix and b"access denied" not in prefix
        if not valid:
            invalid.append(str(target.output_path))
            continue
        valid_paths.add(target.output_path)
        present_paths.append(target.output_path)
        if target.kind == "bhavcopy" and target.target_date is not None:
            official_sessions.add(target.target_date)

    if invalid:
        raise RuntimeError(f"download verification found invalid files: {invalid[:5]}")
    for target in targets:
        counts = per_kind.setdefault(
            target.kind,
            {"requested": 0, "applicable": 0, "out_of_scope": 0, "present": 0, "missing": 0},
        )
        counts["requested"] += 1
        product_start = PRODUCT_START_DATES.get(target.kind)
        applicable = not (
            target.target_date is not None
            and product_start is not None
            and target.target_date < product_start
        )
        # A successfully downloaded primary bhavcopy is the local, official
        # proof that the exchange traded that day. Related daily products are
        # measured only on those sessions, avoiding false holiday gaps.
        if (
            applicable
            and official_sessions
            and target.kind in {"sec_bhavdata", "index_close"}
            and target.target_date not in official_sessions
        ):
            applicable = False
        if not applicable:
            counts["out_of_scope"] += 1
            continue
        counts["applicable"] += 1
        if target.output_path in valid_paths:
            counts["present"] += 1
        else:
            counts["missing"] += 1

    for kind, counts in per_kind.items():
        applicable = counts["applicable"]
        missing_percent = counts["missing"] / max(applicable, 1) * 100.0
        counts["missing_percent"] = round(missing_percent, 2)  # type: ignore[assignment]
        allowed = 0.0 if kind == "current_membership" else max_missing_percent
        if applicable and missing_percent > allowed:
            raise RuntimeError(
                f"{kind} download is incomplete: {counts['missing']}/{applicable} applicable sessions missing "
                f"({missing_percent:.2f}% > {allowed:.2f}%)"
            )
    return {"kinds": per_kind, "inventory": _inventory(present_paths)}


def _verify_benchmark(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise RuntimeError(f"benchmark store is missing: {path}")
    frame = pd.read_parquet(path)
    required = {"date", "benchmark", "level"}
    if frame.empty or not required.issubset(frame.columns):
        raise RuntimeError("benchmark store is empty or has the wrong schema")
    if frame[list(required)].isna().any(axis=None):
        raise RuntimeError("benchmark store contains null required values")
    return {
        "rows": len(frame),
        "benchmarks": int(frame["benchmark"].nunique()),
        "first_date": pd.to_datetime(frame["date"]).min().date().isoformat(),
        "last_date": pd.to_datetime(frame["date"]).max().date().isoformat(),
        "fingerprint": file_fingerprint(path),
    }


def _write_membership(raw_path: Path, output_path: Path) -> dict[str, Any]:
    if not raw_path.exists():
        raise RuntimeError(f"membership bootstrap is missing: {raw_path}")
    frame = pd.read_csv(raw_path)
    if frame.empty:
        raise RuntimeError("membership bootstrap is empty")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_suffix(output_path.suffix + ".tmp")
    frame.to_parquet(temporary, index=False)
    temporary.replace(output_path)
    return {"rows": len(frame), "warning": "current constituents only; not PIT history"}


def _verify_membership(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise RuntimeError(f"membership store is missing: {path}")
    frame = pd.read_parquet(path)
    if frame.empty or not {"ticker", "nse_symbol", "effective_from"}.issubset(frame.columns):
        raise RuntimeError("membership store is empty or has the wrong schema")
    return {"rows": len(frame), "symbols": int(frame["nse_symbol"].nunique()), "fingerprint": file_fingerprint(path)}


def _years_before(anchor: date, years: int) -> date:
    try:
        return anchor.replace(year=anchor.year - years)
    except ValueError:
        return anchor.replace(month=2, day=28, year=anchor.year - years)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download, normalize, verify, and import official NSE daily data with checkpoints."
    )
    parser.add_argument("--start", default=None, help="Start date YYYY-MM-DD; overrides --lookback-years")
    parser.add_argument("--end", default=date.today().isoformat(), help="End date YYYY-MM-DD")
    parser.add_argument("--lookback-years", type=int, default=5)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--sleep-seconds", type=float, default=0.1)
    parser.add_argument("--progress-every", type=int, default=50)
    parser.add_argument("--parse-budget", type=float, default=120.0)
    parser.add_argument("--import-batch-size", type=int, default=500)
    parser.add_argument("--max-missing-percent", type=float, default=20.0)
    parser.add_argument("--raw-dir", default=str(INDIA_DATASETS_ROOT / "raw" / "nse"))
    parser.add_argument("--store-dir", default=str(INDIA_DATASETS_ROOT / "bhavcopy_stores"))
    parser.add_argument("--checkpoint-path", default=None)
    parser.add_argument("--force-download", action="store_true")
    parser.add_argument("--no-verify-tls", action="store_true")
    parser.add_argument("--skip-sec-bhavdata", action="store_true")
    parser.add_argument("--skip-index-close", action="store_true")
    parser.add_argument("--no-membership", action="store_true")
    parser.add_argument("--skip-database-import", action="store_true")
    parser.add_argument(
        "--keep-intermediate-files",
        action="store_true",
        help="Keep raw downloads, parse shards, and temporary manifests after final verification",
    )
    parser.add_argument("--status", action="store_true", help="Print checkpoint state without running stages")
    parser.add_argument("--restart-stage", choices=STAGES, default=None)
    parser.add_argument("--stop-after", choices=STAGES, default=None)
    return parser


def run_pipeline(args: argparse.Namespace) -> dict[str, Any]:
    end = date.fromisoformat(args.end)
    start = date.fromisoformat(args.start) if args.start else _years_before(end, args.lookback_years)
    if end < start:
        raise ValueError("--end must be on or after --start")
    if args.lookback_years < 1 or args.parse_budget <= 0 or args.import_batch_size < 1:
        raise ValueError("lookback years, parse budget, and import batch size must be positive")
    args.start = start.isoformat()
    args.end = end.isoformat()

    raw_dir = Path(args.raw_dir).expanduser().resolve()
    store_dir = Path(args.store_dir).expanduser().resolve()
    storage = load_storage_settings()
    database_identity = str(storage.sqlite_path) if storage.sqlite_path else storage.database_url.split(":", 1)[0]
    configuration = {
        "start": args.start,
        "end": args.end,
        "raw_dir": str(raw_dir),
        "store_dir": str(store_dir),
        "database": database_identity,
        "skip_sec_bhavdata": args.skip_sec_bhavdata,
        "skip_index_close": args.skip_index_close,
        "membership": not args.no_membership,
        "database_import": not args.skip_database_import,
    }
    checkpoint_path = (
        Path(args.checkpoint_path).expanduser().resolve()
        if args.checkpoint_path
        else CACHE_ROOT.parent
        / "checkpoints"
        / f"india_data_{args.start}_{args.end}.json"
    )
    checkpoint = Checkpoint(checkpoint_path, configuration)
    if args.restart_stage:
        checkpoint.reset_from(args.restart_stage)
    if args.status:
        print(json.dumps({"checkpoint": str(checkpoint_path), **checkpoint.state}, indent=2, default=str))
        return checkpoint.state

    download_args = _download_arguments(args, raw_dir)
    engine = build_engine(storage)
    try:
        raw_bhavcopy = raw_dir / "raw_bhavcopy"
        raw_sec = raw_dir / "raw_sec_bhavdata"
        shard_dir = store_dir / "_shards"
        parse_manifest = store_dir / "_parse_manifest.json"
        price_path = store_dir / "bhavcopy_prices.parquet"
        benchmark_path = store_dir / "benchmark_levels.parquet"
        membership_path = store_dir / "pit_membership.parquet"

        durable_paths = {"prices": price_path}
        if not args.skip_index_close:
            durable_paths["benchmark"] = benchmark_path
        if not args.no_membership:
            durable_paths["membership"] = membership_path

        def active_cleanup_contract() -> dict[str, Any] | None:
            cleanup_stage = checkpoint.stage("cleanup")
            contract = cleanup_stage.get("details", {}).get("contract")
            if cleanup_stage.get("status") not in {
                "running",
                "interrupted",
                "failed",
                "completed",
            } or not isinstance(contract, dict):
                return None
            artifacts = contract.get("artifacts", {})
            if not all(
                isinstance(artifacts.get(name), dict)
                and _fingerprint_matches(path, artifacts[name])
                for name, path in durable_paths.items()
            ):
                return None
            return contract

        def cleaned_upstream(stage: str) -> dict[str, Any] | None:
            contract = active_cleanup_contract()
            if contract is None:
                return None
            return {
                "state": "cleaned_after_final_verification",
                "stage": stage,
                "durable_artifacts": contract["artifacts"],
            }

        def verify_download() -> dict[str, Any]:
            cleaned = cleaned_upstream("download")
            if cleaned is not None:
                return cleaned
            return verify_download_stage(
                download_args,
                raw_dir,
                max_missing_percent=args.max_missing_percent,
            )

        stage_actions: list[tuple[str, Callable[[], dict[str, Any]], Callable[[], dict[str, Any]]]] = []
        stage_actions.append(("database", lambda: ensure_database_schema(engine), lambda: verify_database_schema(engine)))
        stage_actions.append(
            (
                "download",
                lambda: run_download(download_args),
                verify_download,
            )
        )

        def run_parse() -> dict[str, Any]:
            while True:
                before = parse_status(
                    raw_bhavcopy=raw_bhavcopy,
                    raw_sec=raw_sec,
                    shard_dir=shard_dir,
                    manifest_path=parse_manifest,
                )
                current = stage_parse(
                    args.parse_budget,
                    raw_bhavcopy=raw_bhavcopy,
                    raw_sec=raw_sec,
                    shard_dir=shard_dir,
                    manifest_path=parse_manifest,
                )
                checkpoint.update_running("parse", current)
                if current["errors"]:
                    sample = dict(list(current["errors"].items())[:5])
                    raise RuntimeError(f"raw file parsing failed; rerun will retry these files: {sample}")
                if current["complete"]:
                    return current
                if current["done"] <= before["done"]:
                    raise RuntimeError("parser made no checkpoint progress")

        def verify_parse() -> dict[str, Any]:
            cleaned = cleaned_upstream("parse")
            if cleaned is not None:
                return cleaned
            current = parse_status(
                raw_bhavcopy=raw_bhavcopy,
                raw_sec=raw_sec,
                shard_dir=shard_dir,
                manifest_path=parse_manifest,
            )
            if not current["complete"] or current["errors"] or current["shards"] < 1:
                raise RuntimeError(f"parse stage is incomplete: {current}")
            return current

        stage_actions.append(("parse", run_parse, verify_parse))

        def finalize_action() -> dict[str, Any]:
            summary = stage_finalize(shard_dir=shard_dir, out_dir=store_dir)
            return {"build": summary, "shard_inventory": _inventory(sorted(shard_dir.glob("shard_*.parquet")))}

        def verify_finalize() -> dict[str, Any]:
            if cleaned_upstream("finalize") is None:
                saved = checkpoint.stage("finalize").get("details", {}).get("shard_inventory")
                current_inventory = _inventory(sorted(shard_dir.glob("shard_*.parquet")))
                if saved and saved != current_inventory:
                    raise RuntimeError("normalized shard inventory changed after finalization")
            return verify_price_store(price_path)

        stage_actions.append(("finalize", finalize_action, verify_finalize))

        if args.skip_index_close:
            checkpoint.skip("benchmark", "--skip-index-close")
        else:
            stage_actions.append(
                (
                    "benchmark",
                    lambda: stage_benchmark(
                        raw_index=raw_dir / "raw_index_close",
                        benchmark_csv=raw_dir / "benchmark_levels.csv",
                        out_dir=store_dir,
                    ),
                    lambda: _verify_benchmark(benchmark_path),
                )
            )

        if args.no_membership:
            checkpoint.skip("membership", "--no-membership")
        else:
            raw_membership = raw_dir / "pit_membership_BOOTSTRAP_CURRENT_ONLY.csv"
            stage_actions.append(
                (
                    "membership",
                    lambda: _write_membership(raw_membership, membership_path),
                    lambda: _verify_membership(membership_path),
                )
            )

        if args.skip_database_import:
            checkpoint.skip("database_import", "--skip-database-import")
        else:
            def import_action() -> dict[str, Any]:
                fingerprint = file_fingerprint(price_path)
                saved = checkpoint.stage("database_import").get("details", {})
                start_row = int(saved.get("next_row", 0)) if saved.get("fingerprint") == fingerprint else 0

                def progress(details: dict[str, Any]) -> None:
                    checkpoint.update_running(
                        "database_import",
                        {"fingerprint": fingerprint, **details},
                    )
                    print(
                        f"[database_import] committed {details['next_row']:,}/{details['total_rows']:,} rows",
                        flush=True,
                    )

                imported = import_bhavcopy_price_store(
                    engine,
                    price_path,
                    membership_path=membership_path if membership_path.exists() else None,
                    batch_size=args.import_batch_size,
                    start_row=start_row,
                    progress=progress,
                )
                return {"fingerprint": fingerprint, **imported}

            def verify_import() -> dict[str, Any]:
                saved_fingerprint = checkpoint.stage("database_import").get("details", {}).get("fingerprint")
                if saved_fingerprint and saved_fingerprint != file_fingerprint(price_path):
                    raise RuntimeError("price store changed after the database import checkpoint")
                return verify_database_import(engine, price_path)

            stage_actions.append(("database_import", import_action, verify_import))

        def final_verification() -> dict[str, Any]:
            result = {
                "database": verify_database_schema(engine),
                "download": verify_download(),
                "parse": verify_parse(),
                "prices": verify_price_store(price_path),
            }
            if not args.skip_index_close:
                result["benchmark"] = _verify_benchmark(benchmark_path)
            if not args.no_membership:
                result["membership"] = _verify_membership(membership_path)
            if not args.skip_database_import:
                result["database_import"] = verify_database_import(engine, price_path)
            return result

        stage_actions.append(("final_verification", lambda: {}, final_verification))

        if args.keep_intermediate_files:
            stage_actions.append(
                (
                    "cleanup",
                    lambda: {"kept": True, "reason": "--keep-intermediate-files"},
                    lambda: {"kept": True},
                )
            )
        else:
            def cleanup_action() -> dict[str, Any]:
                contract = active_cleanup_contract()
                if contract is None:
                    # Re-run every durable verification immediately before the
                    # deletion boundary, then checkpoint the retained files.
                    final_verification()
                    candidates = _cleanup_candidates(download_args, raw_dir, store_dir)
                    contract = {
                        "created_at": utc_iso(),
                        "artifacts": {
                            name: file_fingerprint(path)
                            for name, path in durable_paths.items()
                        },
                        "initial_intermediates": _inventory(candidates),
                    }
                    checkpoint.update_running("cleanup", {"contract": contract})

                candidates = _cleanup_candidates(download_args, raw_dir, store_dir)
                removed_now = _remove_cleanup_candidates(
                    candidates,
                    allowed_roots=(raw_dir, store_dir),
                )
                _remove_empty_pipeline_directories(raw_dir, store_dir)
                return {
                    "contract": contract,
                    "removed_in_this_attempt": removed_now,
                }

            def verify_cleanup() -> dict[str, Any]:
                contract = active_cleanup_contract()
                if contract is None:
                    raise RuntimeError("cleanup has no valid durable-artifact contract")
                remaining = _inventory(_cleanup_candidates(download_args, raw_dir, store_dir))
                if remaining["files"]:
                    raise RuntimeError(
                        f"cleanup left {remaining['files']} intermediate files "
                        f"({remaining['bytes']} bytes)"
                    )
                initial = contract["initial_intermediates"]
                print(
                    f"[cleanup] reclaimed {initial['bytes'] / (1024 * 1024):,.1f} MiB "
                    f"from {initial['files']:,} intermediate files; durable outputs preserved",
                    flush=True,
                )
                return {
                    "files_removed": initial["files"],
                    "bytes_reclaimed": initial["bytes"],
                    "durable_artifacts_preserved": sorted(contract["artifacts"]),
                }

            stage_actions.append(("cleanup", cleanup_action, verify_cleanup))

        for name, action, verify in stage_actions:
            checkpoint.run_stage(name, action, verify)
            if args.stop_after == name:
                print(f"Stopped after requested stage: {name}", flush=True)
                break
    finally:
        engine.dispose()

    print(f"Checkpoint: {checkpoint_path}", flush=True)
    return checkpoint.state


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        run_pipeline(args)
    except KeyboardInterrupt:
        print("Pipeline stopped safely. Run the same command to resume.", flush=True)
        return 130
    except Exception as exc:
        print(f"Pipeline failed: {type(exc).__name__}: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
