"""Portable SQLAlchemy types and model mixins."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, JSON, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

# Re-exported so the many modules importing these from here keep working; the
# definitions now live in the platform kernel so that contracts/ can use them
# without depending on SQLAlchemy.
from investment_research.platform.time import ensure_utc, utc_now


class UTCDateTime(TypeDecorator[datetime]):
    """Store UTC consistently while retaining timezone-aware Python values."""

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):  # type: ignore[no-untyped-def]
        return dialect.type_descriptor(DateTime(timezone=dialect.name == "postgresql"))

    def process_bind_param(self, value: datetime | None, dialect):  # type: ignore[no-untyped-def]
        if value is None:
            return None
        normalized = ensure_utc(value)
        if dialect.name == "sqlite":
            return normalized.replace(tzinfo=None)
        return normalized

    def process_result_value(self, value: datetime | None, dialect):  # type: ignore[no-untyped-def]
        if value is None:
            return None
        return ensure_utc(value)


JSON_VALUE = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class ProvenanceMixin:
    """Lineage carried by every provider-normalized record."""

    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_record_id: Mapped[str | None] = mapped_column(String(256))
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    available_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    raw_payload_id: Mapped[str | None] = mapped_column(String(36))
    parser_version: Mapped[str] = mapped_column(String(64), nullable=False, default="1")
    parse_warnings: Mapped[list[Any]] = mapped_column(JSON_VALUE, nullable=False, default=list)


__all__ = [
    "Base",
    "JSON_VALUE",
    "ProvenanceMixin",
    "UTCDateTime",
    "ensure_utc",
    "utc_now",
]
