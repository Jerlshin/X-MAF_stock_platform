"""Storage settings for the canonical India ingestion database."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from investment_research.platform.paths import (
    INDIA_INGESTION_DB_PATH,
    INDIA_RAW_PAYLOAD_ROOT,
    WORKTREE_ROOT,
)


def _resolve_path(value: str | Path, *, root: Path = WORKTREE_ROOT) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def sqlite_database_url(path: str | Path) -> str:
    """Return an absolute SQLAlchemy SQLite URL for ``path``."""

    resolved = _resolve_path(path)
    return f"sqlite+pysqlite:///{resolved.as_posix()}"


@dataclass(frozen=True)
class StorageSettings:
    """Process-local storage configuration with secret-safe repr output."""

    database_url: str = field(repr=False)
    sqlite_path: Path | None
    raw_payload_root: Path
    sqlite_busy_timeout_ms: int = 5_000

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


def load_storage_settings(
    environ: Mapping[str, str] | None = None,
    *,
    worktree_root: Path = WORKTREE_ROOT,
) -> StorageSettings:
    """Load settings without reading dotenv files.

    Executable entry points remain responsible for calling
    ``load_project_environment``. Tests can pass an explicit mapping without
    mutating process state.
    """

    env = os.environ if environ is None else environ
    configured_url = str(env.get("STOCKSTART_DB_URL", "")).strip()
    configured_path = str(env.get("INDIA_DATA_DB_PATH", "")).strip()
    raw_root_value = str(env.get("INDIA_RAW_PAYLOAD_ROOT", "")).strip()

    if configured_url:
        database_url = configured_url
        sqlite_path = None
        if configured_url.startswith("sqlite"):
            marker = ":///"
            if marker not in configured_url:
                raise ValueError("STOCKSTART_DB_URL SQLite URLs must use an absolute file path")
            raw_path = configured_url.split(marker, 1)[1]
            if raw_path not in {"", ":memory:"}:
                if not raw_path.startswith("/"):
                    raise ValueError("STOCKSTART_DB_URL SQLite URLs must use an absolute file path")
                sqlite_path = Path(raw_path).resolve()
    else:
        sqlite_path = _resolve_path(
            configured_path or INDIA_INGESTION_DB_PATH,
            root=worktree_root,
        )
        database_url = f"sqlite+pysqlite:///{sqlite_path.as_posix()}"

    raw_payload_root = _resolve_path(
        raw_root_value or INDIA_RAW_PAYLOAD_ROOT,
        root=worktree_root,
    )
    timeout_raw = str(env.get("INDIA_SQLITE_BUSY_TIMEOUT_MS", "5000")).strip()
    try:
        busy_timeout_ms = int(timeout_raw)
    except ValueError as exc:
        raise ValueError("INDIA_SQLITE_BUSY_TIMEOUT_MS must be an integer") from exc
    if busy_timeout_ms < 0:
        raise ValueError("INDIA_SQLITE_BUSY_TIMEOUT_MS must be non-negative")

    return StorageSettings(
        database_url=database_url,
        sqlite_path=sqlite_path,
        raw_payload_root=raw_payload_root,
        sqlite_busy_timeout_ms=busy_timeout_ms,
    )


__all__ = ["StorageSettings", "load_storage_settings", "sqlite_database_url"]
