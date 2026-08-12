"""Index level and market-mover repositories."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import Engine, select

from investment_research.data.store.base import ensure_utc
from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import IndexBar, IndexLevel, MacroObservation, MarketMover
from investment_research.data.store.records import (
    IndexBarRecord,
    IndexLevelRecord,
    MacroObservationRecord,
    MarketMoverRecord,
)
from investment_research.data.store.repositories.evidence import stable_evidence_id


class MarketRepository:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    def upsert_indices(self, records: Iterable[IndexLevelRecord]) -> int:
        changed = 0
        with session_scope(self.engine) as session:
            for item in records:
                observed = ensure_utc(item.observed_at)
                code = item.index_code.strip().upper()
                row = session.scalar(select(IndexLevel).where(
                    IndexLevel.index_code == code, IndexLevel.observed_at == observed,
                    IndexLevel.source == item.source,
                ))
                values = {
                    "value": item.value, "change": item.change,
                    "change_percent": item.change_percent, "exchange": item.exchange,
                    **item.provenance(),
                }
                if row is None:
                    session.add(IndexLevel(index_code=code, observed_at=observed, **values)); changed += 1
                elif any(getattr(row, key) != value for key, value in values.items()):
                    for key, value in values.items(): setattr(row, key, value)
                    changed += 1
        return changed

    def upsert_index_bars(self, records: Iterable[IndexBarRecord]) -> int:
        """Upsert daily bars, allowing only equal/higher-ranked replacement."""

        changed = 0
        with session_scope(self.engine) as session:
            for item in records:
                code = item.index_code.strip().upper()
                row = session.scalar(select(IndexBar).where(
                    IndexBar.index_code == code,
                    IndexBar.session_date == item.session_date,
                ))
                if row is not None and int(item.source_rank) < int(row.source_rank):
                    continue
                values = {
                    "open": float(item.open), "high": float(item.high), "low": float(item.low),
                    "close": float(item.close), "previous_close": item.previous_close,
                    "volume": item.volume, "turnover": item.turnover,
                    "exchange": item.exchange.strip().upper(), "source_rank": int(item.source_rank),
                    "is_provisional": bool(item.is_provisional),
                    "quality_flags": list(item.quality_flags), **item.provenance(),
                }
                if row is None:
                    session.add(IndexBar(index_code=code, session_date=item.session_date, **values))
                    changed += 1
                elif any(getattr(row, key) != value for key, value in values.items()):
                    for key, value in values.items():
                        setattr(row, key, value)
                    changed += 1
        return changed

    def upsert_macro(self, records: Iterable[MacroObservationRecord]) -> int:
        changed = 0
        with session_scope(self.engine) as session:
            for item in records:
                code = item.series_code.strip().upper()
                observed = ensure_utc(item.observed_at)
                source = item.source.strip().lower()
                row = session.scalar(select(MacroObservation).where(
                    MacroObservation.series_code == code,
                    MacroObservation.observed_at == observed,
                    MacroObservation.source == source,
                ))
                values = {
                    "value": float(item.value), "unit": item.unit,
                    "frequency": item.frequency, **item.provenance(),
                }
                if row is None:
                    session.add(MacroObservation(series_code=code, observed_at=observed, **values))
                    changed += 1
                elif any(getattr(row, key) != value for key, value in values.items()):
                    for key, value in values.items():
                        setattr(row, key, value)
                    changed += 1
        return changed

    def upsert_movers(self, records: Iterable[MarketMoverRecord]) -> int:
        changed = 0
        with session_scope(self.engine) as session:
            for item in records:
                symbol = item.symbol.strip().upper().removesuffix(".NS")
                observed = ensure_utc(item.observed_at)
                identifier = item.id or stable_evidence_id(item.list_kind, observed.isoformat(), symbol, item.source)
                row = session.get(MarketMover, identifier)
                values = {
                    "list_kind": item.list_kind, "observed_at": observed, "symbol": symbol,
                    "rank": item.rank, "price": item.price, "change": item.change,
                    "change_percent": item.change_percent, "volume": item.volume,
                    "vendor_labels": dict(item.vendor_labels), **item.provenance(),
                }
                if row is None:
                    session.add(MarketMover(id=identifier, **values)); changed += 1
                elif any(getattr(row, key) != value for key, value in values.items()):
                    for key, value in values.items(): setattr(row, key, value)
                    changed += 1
        return changed

    def index_history(self, code: str, start: datetime, end: datetime, *, known_by: datetime) -> list[IndexLevel]:
        with session_scope(self.engine) as session:
            return list(session.scalars(select(IndexLevel).where(
                IndexLevel.index_code == code.strip().upper(),
                IndexLevel.observed_at >= ensure_utc(start), IndexLevel.observed_at <= ensure_utc(end),
                IndexLevel.available_at <= ensure_utc(known_by),
            ).order_by(IndexLevel.observed_at)))

    def daily_index_bars(self, code: str, start: datetime, end: datetime, *, known_by: datetime) -> list[IndexBar]:
        with session_scope(self.engine) as session:
            return list(session.scalars(select(IndexBar).where(
                IndexBar.index_code == code.strip().upper(),
                IndexBar.session_date >= ensure_utc(start).date(),
                IndexBar.session_date <= ensure_utc(end).date(),
                IndexBar.available_at <= ensure_utc(known_by),
            ).order_by(IndexBar.session_date)))

    def macro_series(
        self,
        series_codes: Iterable[str],
        start: datetime,
        end: datetime,
        *,
        known_by: datetime,
    ) -> list[MacroObservation]:
        codes = tuple({code.strip().upper() for code in series_codes})
        if not codes:
            return []
        with session_scope(self.engine) as session:
            return list(session.scalars(select(MacroObservation).where(
                MacroObservation.series_code.in_(codes),
                MacroObservation.observed_at >= ensure_utc(start),
                MacroObservation.observed_at <= ensure_utc(end),
                MacroObservation.available_at <= ensure_utc(known_by),
            ).order_by(MacroObservation.observed_at, MacroObservation.series_code)))

    def movers(self, start: datetime, end: datetime, *, known_by: datetime) -> list[MarketMover]:
        with session_scope(self.engine) as session:
            return list(session.scalars(select(MarketMover).where(
                MarketMover.observed_at >= ensure_utc(start), MarketMover.observed_at <= ensure_utc(end),
                MarketMover.available_at <= ensure_utc(known_by),
            ).order_by(MarketMover.observed_at.desc(), MarketMover.list_kind, MarketMover.rank)))


__all__ = ["MarketRepository"]
