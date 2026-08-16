"""PID-safe SQLAlchemy engine and session lifecycle."""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from investment_research.platform.settings.storage import StorageSettings, load_storage_settings


_LOCK = threading.Lock()
_ENGINE: Engine | None = None
_ENGINE_PID: int | None = None
_ENGINE_URL: str | None = None


def _prepare_sqlite_path(settings: StorageSettings) -> None:
    if settings.sqlite_path is not None:
        Path(settings.sqlite_path).parent.mkdir(parents=True, exist_ok=True)


def _install_sqlite_pragmas(engine: Engine, settings: StorageSettings) -> None:
    if engine.dialect.name != "sqlite":
        return

    @event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_connection, _connection_record):  # type: ignore[no-untyped-def]
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(f"PRAGMA busy_timeout={settings.sqlite_busy_timeout_ms}")
            cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()


def build_engine(settings: StorageSettings | None = None) -> Engine:
    """Build an uncached engine for the current process."""

    resolved = settings or load_storage_settings()
    _prepare_sqlite_path(resolved)
    connect_args = {}
    if resolved.is_sqlite:
        connect_args = {
            "check_same_thread": False,
            "timeout": resolved.sqlite_busy_timeout_ms / 1_000,
        }
    engine = create_engine(
        resolved.database_url,
        future=True,
        pool_pre_ping=True,
        connect_args=connect_args,
    )
    _install_sqlite_pragmas(engine, resolved)
    return engine


def get_engine(settings: StorageSettings | None = None) -> Engine:
    """Return one engine per PID and database URL.

    A spawned or forked worker never reuses its parent's connection pool.
    """

    global _ENGINE, _ENGINE_PID, _ENGINE_URL
    resolved = settings or load_storage_settings()
    pid = os.getpid()
    with _LOCK:
        if _ENGINE is not None and (_ENGINE_PID != pid or _ENGINE_URL != resolved.database_url):
            _ENGINE.dispose()
            _ENGINE = None
        if _ENGINE is None:
            _ENGINE = build_engine(resolved)
            _ENGINE_PID = pid
            _ENGINE_URL = resolved.database_url
        return _ENGINE


def dispose_engine() -> None:
    global _ENGINE, _ENGINE_PID, _ENGINE_URL
    with _LOCK:
        if _ENGINE is not None:
            _ENGINE.dispose()
        _ENGINE = None
        _ENGINE_PID = None
        _ENGINE_URL = None


def create_schema(engine: Engine | None = None) -> None:
    """Create the current schema for tests; deployed databases use Alembic."""

    from investment_research.data.store.base import Base
    from investment_research.data.store import models as _models  # noqa: F401

    Base.metadata.create_all(engine or get_engine())


@contextmanager
def session_scope(engine: Engine | None = None) -> Iterator[Session]:
    factory = sessionmaker(bind=engine or get_engine(), expire_on_commit=False, future=True)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


__all__ = ["build_engine", "create_schema", "dispose_engine", "get_engine", "session_scope"]
