"""Official-session-aware isolated India price gap filling."""

from __future__ import annotations

from datetime import date, datetime, time, timezone

from sqlalchemy import Engine, distinct, select

from investment_research.data.ingestion.quality import audit_bar_records
from investment_research.data.acquisition.india.yfinance_india import fetch_yfinance_gap_bars
from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import PriceBar
from investment_research.data.store.repositories import OperationsRepository, PriceRepository


OFFICIAL_SOURCES = ("nse_legacy_bhavcopy", "nse_udiff_bhavcopy")


def official_sessions(engine: Engine, *, start: date, end: date) -> tuple[date, ...]:
    """Use dates present in official exchange files as the local session calendar."""

    start_at = datetime.combine(start, time.min, tzinfo=timezone.utc)
    end_at = datetime.combine(end, time.max, tzinfo=timezone.utc)
    with session_scope(engine) as session:
        values = session.scalars(
            select(distinct(PriceBar.bar_at)).where(
                PriceBar.interval == "1d", PriceBar.source.in_(OFFICIAL_SOURCES),
                PriceBar.bar_at >= start_at, PriceBar.bar_at <= end_at,
            ).order_by(PriceBar.bar_at)
        )
        return tuple(value.date() for value in values)


def missing_official_sessions(engine: Engine, symbol: str, *, start: date, end: date) -> tuple[date, ...]:
    expected = set(official_sessions(engine, start=start, end=end))
    normalized = symbol.strip().upper().removesuffix(".NS")
    with session_scope(engine) as session:
        present = {
            value.date() for value in session.scalars(select(PriceBar.bar_at).where(
                PriceBar.symbol == normalized, PriceBar.interval == "1d",
                PriceBar.bar_at >= datetime.combine(start, time.min, tzinfo=timezone.utc),
                PriceBar.bar_at <= datetime.combine(end, time.max, tzinfo=timezone.utc),
            ))
        }
    return tuple(sorted(expected - present))


def fill_isolated_gaps(
    symbols: list[str],
    *,
    start: date,
    end: date,
    engine: Engine | None = None,
    downloader=None,
) -> dict[str, object]:
    active_engine = engine or get_engine()
    gaps = {symbol: missing_official_sessions(active_engine, symbol, start=start, end=end) for symbol in symbols}
    wanted = [symbol for symbol, dates in gaps.items() if dates]
    candidates = fetch_yfinance_gap_bars(wanted, start=start, end=end, downloader=downloader)
    allowed = {
        (symbol.strip().upper().removesuffix(".NS"), session)
        for symbol, dates in gaps.items() for session in dates
    }
    isolated = [item for item in candidates if (item.symbol, item.bar_at.date()) in allowed]
    operations = OperationsRepository(active_engine)
    accepted, quarantined = audit_bar_records(isolated, operations=operations)
    summary = PriceRepository(active_engine).upsert_bars(accepted)
    return {
        "symbols_with_gaps": len(wanted), "missing_sessions": sum(len(value) for value in gaps.values()),
        "downloaded_candidates": len(candidates), "accepted_isolated_gaps": len(accepted),
        "quarantined": quarantined, "inserted": summary.inserted,
        "updated": summary.updated, "unchanged": summary.unchanged,
    }


__all__ = ["fill_isolated_gaps", "missing_official_sessions", "official_sessions"]
