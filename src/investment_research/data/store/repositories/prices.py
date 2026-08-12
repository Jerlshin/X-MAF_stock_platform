"""Daily OHLC repository with field-group source precedence."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Engine, select

from investment_research.data.store.base import ensure_utc
from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import PriceBar
from investment_research.data.store.records import PriceBarRecord


SOURCE_QUALITY_FLAGS = frozenset({
    "NON_PRIMARY_OHLC_SOURCE", "PRIMARY_BHAVCOPY_OHLC_MISSING", "SECONDARY_GAP_FILL",
})


@dataclass(frozen=True)
class UpsertSummary:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0


def _record(row: PriceBar) -> PriceBarRecord:
    return PriceBarRecord(
        symbol=row.symbol,
        interval=row.interval,
        bar_at=row.bar_at,
        open=row.open,
        high=row.high,
        low=row.low,
        close=row.close,
        previous_close=row.previous_close,
        adjusted_open=row.adjusted_open,
        adjusted_high=row.adjusted_high,
        adjusted_low=row.adjusted_low,
        adjusted_close=row.adjusted_close,
        volume=row.volume,
        turnover=row.turnover,
        delivery_quantity=row.delivery_quantity,
        delivery_percent=row.delivery_percent,
        ohlc_source_rank=row.ohlc_source_rank,
        volume_source_rank=row.volume_source_rank,
        delivery_source_rank=row.delivery_source_rank,
        is_provisional=row.is_provisional,
        quality_flags=tuple(row.quality_flags or ()),
        source=row.source,
        source_record_id=row.source_record_id,
        fetched_at=row.fetched_at,
        available_at=row.available_at,
        raw_payload_id=row.raw_payload_id,
        parser_version=row.parser_version,
        parse_warnings=tuple(row.parse_warnings or ()),
    )


def _apply_group(row: PriceBar, item: PriceBarRecord, fields: Sequence[str], rank_field: str) -> bool:
    current_rank = int(getattr(row, rank_field))
    incoming_rank = int(getattr(item, rank_field))
    changed = False
    for field_name in fields:
        incoming = getattr(item, field_name)
        current = getattr(row, field_name)
        eligible = incoming is not None and (incoming_rank >= current_rank or current is None)
        if eligible and current != incoming:
            setattr(row, field_name, incoming)
            changed = True
    if incoming_rank > current_rank and any(getattr(item, name) is not None for name in fields):
        setattr(row, rank_field, incoming_rank)
        changed = True
    return changed


class PriceRepository:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    def upsert_bars(self, records: Iterable[PriceBarRecord]) -> UpsertSummary:
        inserted = updated = unchanged = 0
        with session_scope(self.engine) as session:
            for raw in records:
                item = raw.validated()
                key = (item.symbol, item.interval, item.bar_at)
                row = session.get(PriceBar, key)
                if row is None:
                    session.add(
                        PriceBar(
                            **{
                                **item.__dict__,
                                "quality_flags": list(item.quality_flags),
                                "parse_warnings": list(item.parse_warnings),
                            }
                        )
                    )
                    inserted += 1
                    continue

                previous_ohlc_rank = int(row.ohlc_source_rank)
                ohlc_changed = _apply_group(
                    row,
                    item,
                    (
                        "open",
                        "high",
                        "low",
                        "close",
                        "previous_close",
                        "adjusted_open",
                        "adjusted_high",
                        "adjusted_low",
                        "adjusted_close",
                    ),
                    "ohlc_source_rank",
                )
                changed = ohlc_changed
                changed |= _apply_group(row, item, ("volume", "turnover"), "volume_source_rank")
                changed |= _apply_group(
                    row,
                    item,
                    ("delivery_quantity", "delivery_percent"),
                    "delivery_source_rank",
                )
                existing_flags = set(row.quality_flags or ())
                if ohlc_changed and item.ohlc_source_rank > previous_ohlc_rank:
                    existing_flags -= SOURCE_QUALITY_FLAGS
                merged_flags = sorted(existing_flags | set(item.quality_flags))
                if merged_flags != list(row.quality_flags or ()):
                    row.quality_flags = merged_flags
                    changed = True
                if ohlc_changed and item.ohlc_source_rank >= row.ohlc_source_rank:
                    row.source = item.source
                    row.source_record_id = item.source_record_id
                    row.fetched_at = item.fetched_at
                    row.available_at = item.available_at
                    row.raw_payload_id = item.raw_payload_id
                    row.parser_version = item.parser_version
                    row.parse_warnings = list(item.parse_warnings)
                    row.is_provisional = item.is_provisional
                if changed:
                    updated += 1
                else:
                    unchanged += 1
        return UpsertSummary(inserted=inserted, updated=updated, unchanged=unchanged)

    def bars(
        self,
        symbols: Sequence[str],
        interval: str,
        start: datetime,
        end: datetime,
        *,
        as_of: datetime,
    ) -> list[PriceBarRecord]:
        normalized_symbols = [symbol.strip().upper().removesuffix(".NS") for symbol in symbols]
        statement = (
            select(PriceBar)
            .where(
                PriceBar.symbol.in_(normalized_symbols),
                PriceBar.interval == ("1d" if interval.lower() in {"day", "daily"} else interval.lower()),
                PriceBar.bar_at >= ensure_utc(start),
                PriceBar.bar_at <= ensure_utc(end),
                PriceBar.available_at <= ensure_utc(as_of),
            )
            .order_by(PriceBar.symbol, PriceBar.bar_at)
        )
        with session_scope(self.engine) as session:
            return [_record(row) for row in session.scalars(statement)]


__all__ = ["PriceRepository", "SOURCE_QUALITY_FLAGS", "UpsertSummary"]
