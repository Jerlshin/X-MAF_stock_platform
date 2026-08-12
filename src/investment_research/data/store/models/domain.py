"""Portable normalized India company, evidence, index, and screener models."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Boolean, Date, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from investment_research.data.store.base import Base, JSON_VALUE, ProvenanceMixin, UTCDateTime, utc_now


def _uuid() -> str:
    return str(uuid.uuid4())


class IndexLevel(ProvenanceMixin, Base):
    __tablename__ = "index_levels"
    __table_args__ = (UniqueConstraint("index_code", "observed_at", "source"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    index_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, index=True)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    change: Mapped[float | None] = mapped_column(Float)
    change_percent: Mapped[float | None] = mapped_column(Float)
    exchange: Mapped[str] = mapped_column(String(16), nullable=False, default="NSE")


class IndexBar(ProvenanceMixin, Base):
    """One completed or explicitly provisional daily index OHLC observation."""

    __tablename__ = "index_bars"
    __table_args__ = (
        UniqueConstraint("index_code", "session_date"),
        Index("ix_index_bars_code_date", "index_code", "session_date"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    index_code: Mapped[str] = mapped_column(String(64), nullable=False)
    session_date: Mapped[date] = mapped_column(Date, nullable=False)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    previous_close: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    turnover: Mapped[float | None] = mapped_column(Float)
    exchange: Mapped[str] = mapped_column(String(16), nullable=False, default="NSE")
    source_rank: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    is_provisional: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    quality_flags: Mapped[list[str]] = mapped_column(JSON_VALUE, nullable=False, default=list)


class MacroObservation(ProvenanceMixin, Base):
    """Point-in-time observation of one India macro or sovereign-yield series."""

    __tablename__ = "macro_observations"
    __table_args__ = (
        UniqueConstraint("series_code", "observed_at", "source"),
        Index("ix_macro_observations_series_at", "series_code", "observed_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    series_code: Mapped[str] = mapped_column(String(64), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False, default="percent")
    frequency: Mapped[str] = mapped_column(String(24), nullable=False, default="daily")


class CompanySnapshot(ProvenanceMixin, Base):
    __tablename__ = "company_snapshots"
    __table_args__ = (UniqueConstraint("symbol", "observed_at", "source"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False, index=True)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, index=True)
    currency: Mapped[str] = mapped_column(String(16), nullable=False, default="INR")
    profile: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)
    analyst_view: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)
    vendor_labels: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)
    market_cap: Mapped[float | None] = mapped_column(Float)
    pe_ratio: Mapped[float | None] = mapped_column(Float)
    pb_ratio: Mapped[float | None] = mapped_column(Float)
    eps: Mapped[float | None] = mapped_column(Float)
    dividend_yield: Mapped[float | None] = mapped_column(Float)
    roe: Mapped[float | None] = mapped_column(Float)
    debt_to_equity: Mapped[float | None] = mapped_column(Float)


class FinancialPeriod(ProvenanceMixin, Base):
    __tablename__ = "financial_periods"
    __table_args__ = (
        UniqueConstraint("symbol", "statement", "period_end", "period_type", "available_at", "source"),
        Index("ix_financial_periods_symbol_available", "symbol", "available_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False)
    statement: Mapped[str] = mapped_column(String(32), nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    period_type: Mapped[str] = mapped_column(String(24), nullable=False, default="annual")
    fiscal_year: Mapped[str | None] = mapped_column(String(16))
    currency: Mapped[str] = mapped_column(String(16), nullable=False, default="INR")
    scale: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    line_items: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)
    availability_is_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ShareholdingPattern(ProvenanceMixin, Base):
    __tablename__ = "shareholding_patterns"
    __table_args__ = (
        UniqueConstraint("symbol", "period_end", "holder_class", "available_at", "source"),
        Index("ix_shareholding_symbol_available", "symbol", "available_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    holder_class: Mapped[str] = mapped_column(String(64), nullable=False)
    percentage: Mapped[float | None] = mapped_column(Float)
    pledged_percentage: Mapped[float | None] = mapped_column(Float)
    availability_is_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class CorporateAction(ProvenanceMixin, Base):
    __tablename__ = "corporate_actions"
    __table_args__ = (UniqueConstraint("symbol", "action_type", "ex_date", "source_record_id", "source"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String(48), nullable=False)
    ex_date: Mapped[date | None] = mapped_column(Date, index=True)
    record_date: Mapped[date | None] = mapped_column(Date)
    announcement_date: Mapped[date | None] = mapped_column(Date)
    value: Mapped[float | None] = mapped_column(Float)
    ratio: Mapped[str | None] = mapped_column(String(64))
    currency: Mapped[str | None] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    canonical_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)


class Announcement(ProvenanceMixin, Base):
    __tablename__ = "announcements"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(96), nullable=False, default="announcement")
    published_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, index=True)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    canonical_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")


class CreditRating(ProvenanceMixin, Base):
    __tablename__ = "credit_ratings"
    __table_args__ = (UniqueConstraint("symbol", "agency", "rating_date", "instrument", "source"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False, index=True)
    agency: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    rating_date: Mapped[date] = mapped_column(Date, nullable=False)
    rating: Mapped[str] = mapped_column(String(64), nullable=False)
    outlook: Mapped[str | None] = mapped_column(String(64))
    instrument: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    canonical_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)


class CompanyDocument(ProvenanceMixin, Base):
    __tablename__ = "company_documents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False, index=True)
    document_type: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), index=True)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    canonical_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    local_path: Mapped[str | None] = mapped_column(String(512))
    extraction_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    extracted_text: Mapped[str] = mapped_column(Text, nullable=False, default="")


class Transcript(ProvenanceMixin, Base):
    __tablename__ = "transcripts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False, index=True)
    call_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    canonical_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    speakers: Mapped[list[Any]] = mapped_column(JSON_VALUE, nullable=False, default=list)


class AnalystSnapshot(ProvenanceMixin, Base):
    __tablename__ = "analyst_snapshots"
    __table_args__ = (UniqueConstraint("symbol", "measure", "snapshot_date", "source"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False, index=True)
    measure: Mapped[str] = mapped_column(String(96), nullable=False)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    value: Mapped[float | None] = mapped_column(Float)
    unit: Mapped[str | None] = mapped_column(String(32))
    provider_age: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)


class MarketMover(ProvenanceMixin, Base):
    __tablename__ = "market_movers"
    __table_args__ = (UniqueConstraint("list_kind", "observed_at", "symbol", "source"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    list_kind: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False, index=True)
    rank: Mapped[int | None] = mapped_column(Integer)
    price: Mapped[float | None] = mapped_column(Float)
    change: Mapped[float | None] = mapped_column(Float)
    change_percent: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    vendor_labels: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)


class ScreenerSnapshot(Base):
    __tablename__ = "screener_snapshots"
    __table_args__ = (
        UniqueConstraint("symbol", "snapshot_at"),
        Index("ix_screener_snapshots_snapshot_symbol", "snapshot_at", "symbol"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False, index=True)
    snapshot_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, index=True)
    price: Mapped[float | None] = mapped_column(Float)
    change_percent: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    relative_volume: Mapped[float | None] = mapped_column(Float)
    market_cap: Mapped[float | None] = mapped_column(Float)
    pe_ratio: Mapped[float | None] = mapped_column(Float)
    pb_ratio: Mapped[float | None] = mapped_column(Float)
    roe: Mapped[float | None] = mapped_column(Float)
    debt_to_equity: Mapped[float | None] = mapped_column(Float)
    dividend_yield: Mapped[float | None] = mapped_column(Float)
    promoter_percentage: Mapped[float | None] = mapped_column(Float)
    promoter_pledged_percentage: Mapped[float | None] = mapped_column(Float)
    fii_percentage: Mapped[float | None] = mapped_column(Float)
    dii_percentage: Mapped[float | None] = mapped_column(Float)
    distance_52w_high_percent: Mapped[float | None] = mapped_column(Float)
    distance_52w_low_percent: Mapped[float | None] = mapped_column(Float)
    sector: Mapped[str | None] = mapped_column(String(128), index=True)
    industry: Mapped[str | None] = mapped_column(String(128), index=True)
    event_flags: Mapped[list[str]] = mapped_column(JSON_VALUE, nullable=False, default=list)
    freshness: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)
    quality_flags: Mapped[list[str]] = mapped_column(JSON_VALUE, nullable=False, default=list)
    stale: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


__all__ = [
    "AnalystSnapshot", "Announcement", "CompanyDocument", "CompanySnapshot",
    "CorporateAction", "CreditRating", "FinancialPeriod", "IndexBar", "IndexLevel",
    "MacroObservation", "MarketMover", "ScreenerSnapshot", "ShareholdingPattern", "Transcript",
]
