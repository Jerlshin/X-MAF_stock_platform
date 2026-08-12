"""Live quote repository with point-in-time reads."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy import Engine, func, select

from investment_research.data.store.base import ensure_utc
from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import LiveQuote
from investment_research.data.store.records import LiveQuoteRecord


def _record(row: LiveQuote) -> LiveQuoteRecord:
    return LiveQuoteRecord(
        symbol=row.symbol,
        observed_at=row.observed_at,
        source_timestamp=row.source_timestamp,
        open=row.open,
        high=row.high,
        low=row.low,
        provider_close=row.provider_close,
        ltp=row.ltp,
        change=row.change,
        change_percent=row.change_percent,
        volume=row.volume,
        depth=dict(row.depth or {}),
        source=row.source,
        source_record_id=row.source_record_id,
        fetched_at=row.fetched_at,
        available_at=row.available_at,
        raw_payload_id=row.raw_payload_id,
        parser_version=row.parser_version,
        parse_warnings=tuple(row.parse_warnings or ()),
    )


class QuoteRepository:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    def upsert(self, records: Iterable[LiveQuoteRecord]) -> int:
        changed = 0
        with session_scope(self.engine) as session:
            for raw in records:
                item = raw.normalized()
                row = session.scalar(
                    select(LiveQuote).where(
                        LiveQuote.symbol == item.symbol,
                        LiveQuote.observed_at == item.observed_at,
                        LiveQuote.source == item.source,
                    )
                )
                values = {
                    "source_timestamp": item.source_timestamp,
                    "open": item.open,
                    "high": item.high,
                    "low": item.low,
                    "provider_close": item.provider_close,
                    "ltp": item.ltp,
                    "change": item.change,
                    "change_percent": item.change_percent,
                    "volume": item.volume,
                    "depth": dict(item.depth),
                    **item.provenance(),
                }
                if row is None:
                    session.add(LiveQuote(symbol=item.symbol, observed_at=item.observed_at, **values))
                    changed += 1
                elif any(getattr(row, key) != value for key, value in values.items()):
                    for key, value in values.items():
                        setattr(row, key, value)
                    changed += 1
        return changed

    def latest_quotes(
        self,
        symbols: Sequence[str],
        *,
        known_by: datetime,
    ) -> list[LiveQuoteRecord]:
        wanted = [value.strip().upper().removesuffix(".NS") for value in symbols]
        boundary = ensure_utc(known_by)
        latest = (
            select(LiveQuote.symbol, func.max(LiveQuote.observed_at).label("observed_at"))
            .where(LiveQuote.symbol.in_(wanted), LiveQuote.available_at <= boundary)
            .group_by(LiveQuote.symbol)
            .subquery()
        )
        statement = (
            select(LiveQuote)
            .join(
                latest,
                (LiveQuote.symbol == latest.c.symbol)
                & (LiveQuote.observed_at == latest.c.observed_at),
            )
            .order_by(LiveQuote.symbol, LiveQuote.fetched_at.desc())
        )
        with session_scope(self.engine) as session:
            seen: set[str] = set()
            result: list[LiveQuoteRecord] = []
            for row in session.scalars(statement):
                if row.symbol in seen:
                    continue
                seen.add(row.symbol)
                result.append(_record(row))
            return result


__all__ = ["QuoteRepository"]
