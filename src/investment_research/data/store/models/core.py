"""High-priority market-data tables for the India ingestion store."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Boolean, Date, Float, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from investment_research.data.store.base import (
    Base,
    JSON_VALUE,
    ProvenanceMixin,
    UTCDateTime,
)


def _uuid() -> str:
    return str(uuid.uuid4())


class Symbol(Base):
    __tablename__ = "symbols"

    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    exchange: Mapped[str] = mapped_column(String(16), nullable=False, default="NSE")
    nse_symbol: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    bse_code: Mapped[str | None] = mapped_column(String(32), unique=True)
    isin: Mapped[str | None] = mapped_column(String(16), unique=True)
    indian_api_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    company_name: Mapped[str | None] = mapped_column(String(256))
    aliases: Mapped[list[str]] = mapped_column(JSON_VALUE, nullable=False, default=list)
    sector: Mapped[str | None] = mapped_column(String(128))
    industry: Mapped[str | None] = mapped_column(String(128))
    active_from: Mapped[date | None] = mapped_column(Date)
    active_to: Mapped[date | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class PriceBar(ProvenanceMixin, Base):
    __tablename__ = "price_bars"
    # The composite primary key covers per-symbol history reads. Market-wide
    # session scans (screener materialization, the post-close job, coverage
    # checks) and provenance/quality audits need their own indexes; see Alembic
    # revision 20260810_0002.
    __table_args__ = (
        Index("ix_price_bars_interval_bar_at", "interval", "bar_at"),
        Index("ix_price_bars_source_bar_at", "source", "bar_at"),
    )

    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), primary_key=True)
    interval: Mapped[str] = mapped_column(String(16), primary_key=True)
    bar_at: Mapped[datetime] = mapped_column(UTCDateTime(), primary_key=True)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    previous_close: Mapped[float | None] = mapped_column(Float)
    adjusted_open: Mapped[float | None] = mapped_column(Float)
    adjusted_high: Mapped[float | None] = mapped_column(Float)
    adjusted_low: Mapped[float | None] = mapped_column(Float)
    adjusted_close: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    turnover: Mapped[float | None] = mapped_column(Float)
    delivery_quantity: Mapped[float | None] = mapped_column(Float)
    delivery_percent: Mapped[float | None] = mapped_column(Float)
    ohlc_source_rank: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    volume_source_rank: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    delivery_source_rank: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_provisional: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    quality_flags: Mapped[list[str]] = mapped_column(JSON_VALUE, nullable=False, default=list)


class LiveQuote(ProvenanceMixin, Base):
    __tablename__ = "live_quotes"
    __table_args__ = (UniqueConstraint("symbol", "observed_at", "source"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), nullable=False, index=True)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, index=True)
    source_timestamp: Mapped[datetime | None] = mapped_column(UTCDateTime())
    open: Mapped[float | None] = mapped_column(Float)
    high: Mapped[float | None] = mapped_column(Float)
    low: Mapped[float | None] = mapped_column(Float)
    provider_close: Mapped[float | None] = mapped_column(Float)
    ltp: Mapped[float | None] = mapped_column(Float)
    change: Mapped[float | None] = mapped_column(Float)
    change_percent: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    depth: Mapped[dict[str, Any]] = mapped_column(JSON_VALUE, nullable=False, default=dict)


class HistoricalSeriesPoint(ProvenanceMixin, Base):
    """Non-OHLC observations such as Price, DMA, volume, and valuations."""

    __tablename__ = "historical_series"

    symbol: Mapped[str] = mapped_column(ForeignKey("symbols.symbol"), primary_key=True)
    metric: Mapped[str] = mapped_column(String(64), primary_key=True)
    observation_date: Mapped[date] = mapped_column(Date, primary_key=True)
    value: Mapped[float | None] = mapped_column(Float)
    frequency: Mapped[str] = mapped_column(String(16), nullable=False, default="daily")
    unit: Mapped[str | None] = mapped_column(String(32))


__all__ = ["HistoricalSeriesPoint", "LiveQuote", "PriceBar", "Symbol"]
