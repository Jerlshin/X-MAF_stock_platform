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

from datetime import date, datetime, timezone


def known_by_datetime(value: str | None) -> datetime:
    """Turn an as-of date into the instant a decision may see evidence up to.

    This is the point-in-time boundary every repository read is filtered
    against, so its two conventions matter:

    - A *historical* date without a time means end of that day (23:59:59Z), so
      everything filed on the decision date is visible.
    - *Today* means now, not end of day, so a run cannot see filings that have
      not happened yet.

    An empty value means today.
    """

    text = str(value or date.today().isoformat()).strip()
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        if parsed.date() == date.today():
            return datetime.now(timezone.utc)
        parsed = parsed.replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""

    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    """Normalise a datetime to timezone-aware UTC."""

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = ["ensure_utc", "known_by_datetime", "utc_now"]
