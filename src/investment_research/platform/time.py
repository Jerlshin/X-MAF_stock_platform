"""Time primitives shared across every layer.

All three of the tree's `utc_now` definitions were byte-identical, and each sat
in a module that also performed I/O — so importing a clock helper pulled in
SQLAlchemy or a SQLite store. Keeping them here lets `contracts/` stay
dependency-free while still normalising timezones consistently.

Every timestamp that crosses a boundary is timezone-aware UTC. A naive datetime
is *assumed* to already be UTC rather than local time: these values come from
SQLite columns and provider payloads that store UTC without an offset, so
attaching the local zone would silently shift them.
"""

from __future__ import annotations

from datetime import datetime, timezone


def utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""

    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    """Normalise a datetime to timezone-aware UTC."""

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = ["ensure_utc", "utc_now"]
