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


def known_by_datetime(value: str | None) -> datetime:
    """Turn an as-of date into the instant a decision may see evidence up to.

    This is the point-in-time boundary every repository read is filtered
    against, so its two conventions matter:

    - A *historical* date without a time means end of that day (23:59:59Z), so
      everything filed on the decision date is visible.
    - *Today* means now, not end of day, so a run cannot see filings that have
      not happened yet.

    An empty value means today.

    "Today" is resolved in **UTC**, not in the machine's local zone. Using
    `date.today()` made the boundary depend on where the process ran: at
    06:55Z on 2026-08-17, a machine in `America/Los_Angeles` still reads
    2026-08-16 locally, so `known_by_datetime("2026-08-17")` took the
    *historical* branch and returned 23:59:59Z — seventeen hours ahead of the
    actual instant, and a direct contradiction of the second rule above. The
    same command on a UTC or IST machine returned `now`. Every other timestamp
    that crosses a boundary in this system is UTC, and the decision boundary
    has to be the same everywhere or two runs of one command are not
    comparable.
    """

    today = datetime.now(timezone.utc).date()
    # Strip before testing for emptiness, not after defaulting. The other order
    # let a whitespace-only as-of date pass the `or` (it is truthy), strip to
    # "", and reach `fromisoformat("")`, which raises — so a blank CLI flag or
    # API field failed the run instead of meaning "today" as documented.
    text = str(value or "").strip() or today.isoformat()
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        if parsed.date() == today:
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
