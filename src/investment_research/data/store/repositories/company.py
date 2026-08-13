"""Point-in-time company, financial, ownership, series, and analyst repositories."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy import Engine, select

from investment_research.data.store.base import ensure_utc
from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import (
    AnalystSnapshot,
    CompanySnapshot,
    FinancialPeriod,
    HistoricalSeriesPoint,
    ShareholdingPattern,
)
from investment_research.data.store.records import (
    AnalystRecord,
    CompanySnapshotRecord,
    FinancialPeriodRecord,
    HistoricalSeriesRecord,
    ShareholdingRecord,
)


def _key(*parts: object) -> str:
    return hashlib.sha256("|".join(str(part) for part in parts).encode("utf-8")).hexdigest()


class CompanyRepository:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    def upsert_snapshots(self, records: Iterable[CompanySnapshotRecord]) -> int:
        changed = 0
        with session_scope(self.engine) as session:
            for item in records:
                symbol = item.symbol.strip().upper().removesuffix(".NS")
                observed = ensure_utc(item.observed_at)
                row = session.scalar(select(CompanySnapshot).where(
                    CompanySnapshot.symbol == symbol,
                    CompanySnapshot.observed_at == observed,
                    CompanySnapshot.source == item.source,
                ))
                values = {
                    "currency": item.currency,
                    "profile": dict(item.profile), "metrics": dict(item.metrics),
                    "analyst_view": dict(item.analyst_view), "vendor_labels": dict(item.vendor_labels),
                    "market_cap": item.market_cap, "pe_ratio": item.pe_ratio, "pb_ratio": item.pb_ratio,
                    "eps": item.eps, "dividend_yield": item.dividend_yield, "roe": item.roe,
                    "debt_to_equity": item.debt_to_equity, **item.provenance(),
                }
                if row is None:
                    session.add(CompanySnapshot(symbol=symbol, observed_at=observed, **values))
                    changed += 1
                elif any(getattr(row, key) != value for key, value in values.items()):
                    for key, value in values.items(): setattr(row, key, value)
                    changed += 1
        return changed

    def upsert_financial_periods(self, records: Iterable[FinancialPeriodRecord]) -> int:
        changed = 0
        with session_scope(self.engine) as session:
            for item in records:
                symbol = item.symbol.strip().upper().removesuffix(".NS")
                available = ensure_utc(item.available_at)
                row = session.scalar(select(FinancialPeriod).where(
                    FinancialPeriod.symbol == symbol,
                    FinancialPeriod.statement == item.statement,
                    FinancialPeriod.period_end == item.period_end,
                    FinancialPeriod.period_type == item.period_type,
                    FinancialPeriod.available_at == available,
                    FinancialPeriod.source == item.source,
                ))
                values = {
                    "fiscal_year": item.fiscal_year, "currency": item.currency, "scale": item.scale,
                    "line_items": dict(item.line_items),
                    "availability_is_estimated": item.availability_is_estimated,
                    **item.provenance(),
                }
                if row is None:
                    session.add(FinancialPeriod(
                        symbol=symbol, statement=item.statement, period_end=item.period_end,
                        period_type=item.period_type, **values,
                    ))
                    changed += 1
                elif row.line_items != values["line_items"]:
                    for key, value in values.items(): setattr(row, key, value)
                    changed += 1
        return changed

    def upsert_shareholding(self, records: Iterable[ShareholdingRecord]) -> int:
        changed = 0
        with session_scope(self.engine) as session:
            for item in records:
                symbol = item.symbol.strip().upper().removesuffix(".NS")
                available = ensure_utc(item.available_at)
                row = session.scalar(select(ShareholdingPattern).where(
                    ShareholdingPattern.symbol == symbol,
                    ShareholdingPattern.period_end == item.period_end,
                    ShareholdingPattern.holder_class == item.holder_class,
                    ShareholdingPattern.available_at == available,
                    ShareholdingPattern.source == item.source,
                ))
                values = {
                    "percentage": item.percentage, "pledged_percentage": item.pledged_percentage,
                    "availability_is_estimated": item.availability_is_estimated,
                    **item.provenance(),
                }
                if row is None:
                    session.add(ShareholdingPattern(
                        symbol=symbol, period_end=item.period_end,
                        holder_class=item.holder_class, **values,
                    ))
                    changed += 1
                elif any(getattr(row, key) != value for key, value in values.items()):
                    for key, value in values.items(): setattr(row, key, value)
                    changed += 1
        return changed

    def upsert_series(self, records: Iterable[HistoricalSeriesRecord]) -> int:
        changed = 0
        with session_scope(self.engine) as session:
            for item in records:
                key = (item.symbol.strip().upper().removesuffix(".NS"), item.metric, item.observation_date)
                row = session.get(HistoricalSeriesPoint, key)
                values = {
                    "value": item.value, "frequency": item.frequency, "unit": item.unit,
                    **item.provenance(),
                }
                if row is None:
                    session.add(HistoricalSeriesPoint(
                        symbol=key[0], metric=key[1], observation_date=key[2], **values,
                    ))
                    changed += 1
                elif any(getattr(row, name) != value for name, value in values.items()):
                    for name, value in values.items(): setattr(row, name, value)
                    changed += 1
        return changed

    def upsert_analyst(self, records: Iterable[AnalystRecord]) -> int:
        changed = 0
        selected: dict[tuple[str, str, object, str], tuple[tuple[object, ...], AnalystRecord]] = {}
        for item in records:
            symbol = item.symbol.strip().upper().removesuffix(".NS")
            source = item.source.strip().lower()
            natural_key = (symbol, item.measure, item.snapshot_date, source)
            priority = (ensure_utc(item.fetched_at), item.id, item.provider_age or "")
            if natural_key not in selected or priority >= selected[natural_key][0]:
                selected[natural_key] = (priority, item)
        with session_scope(self.engine) as session:
            for natural_key in sorted(selected, key=lambda key: tuple(str(part) for part in key)):
                item = selected[natural_key][1]
                symbol = item.symbol.strip().upper().removesuffix(".NS")
                identifier = item.id or _key(symbol, item.measure, item.snapshot_date, item.source)
                row = session.get(AnalystSnapshot, identifier)
                if row is None:
                    row = session.scalar(
                        select(AnalystSnapshot).where(
                            AnalystSnapshot.symbol == symbol,
                            AnalystSnapshot.measure == item.measure,
                            AnalystSnapshot.snapshot_date == item.snapshot_date,
                            AnalystSnapshot.source == item.source.strip().lower(),
                        ).limit(1)
                    )
                values = {
                    "symbol": symbol, "measure": item.measure, "snapshot_date": item.snapshot_date,
                    "value": item.value, "unit": item.unit, "provider_age": item.provider_age,
                    "details": dict(item.details), **item.provenance(),
                }
                if row is None:
                    session.add(AnalystSnapshot(id=identifier, **values)); changed += 1
                elif any(getattr(row, name) != value for name, value in values.items()):
                    for name, value in values.items(): setattr(row, name, value)
                    changed += 1
        return changed

    def latest_snapshot(self, symbol: str, *, known_by: datetime) -> CompanySnapshot | None:
        normalized = symbol.strip().upper().removesuffix(".NS")
        with session_scope(self.engine) as session:
            return session.scalar(
                select(CompanySnapshot)
                .where(CompanySnapshot.symbol == normalized, CompanySnapshot.available_at <= ensure_utc(known_by))
                .order_by(CompanySnapshot.observed_at.desc(), CompanySnapshot.fetched_at.desc())
                .limit(1)
            )

    def financials(self, symbol: str, *, known_by: datetime) -> list[FinancialPeriod]:
        normalized = symbol.strip().upper().removesuffix(".NS")
        with session_scope(self.engine) as session:
            return list(session.scalars(
                select(FinancialPeriod)
                .where(FinancialPeriod.symbol == normalized, FinancialPeriod.available_at <= ensure_utc(known_by))
                .order_by(FinancialPeriod.period_end.desc(), FinancialPeriod.statement)
            ))

    def shareholding(self, symbol: str, *, known_by: datetime) -> list[ShareholdingPattern]:
        normalized = symbol.strip().upper().removesuffix(".NS")
        with session_scope(self.engine) as session:
            return list(session.scalars(
                select(ShareholdingPattern)
                .where(ShareholdingPattern.symbol == normalized, ShareholdingPattern.available_at <= ensure_utc(known_by))
                .order_by(ShareholdingPattern.period_end.desc(), ShareholdingPattern.holder_class)
            ))


__all__ = ["CompanyRepository"]
