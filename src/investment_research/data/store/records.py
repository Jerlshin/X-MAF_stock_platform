"""Detached records returned across the repository boundary."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from investment_research.data.store.base import ensure_utc, utc_now


@dataclass(frozen=True)
class SymbolRecord:
    symbol: str
    nse_symbol: str
    exchange: str = "NSE"
    bse_code: str | None = None
    isin: str | None = None
    indian_api_id: str | None = None
    company_name: str | None = None
    aliases: tuple[str, ...] = ()
    sector: str | None = None
    industry: str | None = None
    active_from: date | None = None
    active_to: date | None = None
    is_active: bool = True

    def normalized(self) -> "SymbolRecord":
        canonical = self.symbol.strip().upper()
        nse = self.nse_symbol.strip().upper()
        if not canonical or not nse:
            raise ValueError("symbol and nse_symbol are required")
        aliases = tuple(sorted({value.strip().upper() for value in self.aliases if value.strip()}))
        return SymbolRecord(
            symbol=canonical,
            nse_symbol=nse,
            exchange=self.exchange.strip().upper() or "NSE",
            bse_code=self.bse_code.strip() if self.bse_code else None,
            isin=self.isin.strip().upper() if self.isin else None,
            indian_api_id=self.indian_api_id.strip() if self.indian_api_id else None,
            company_name=self.company_name.strip() if self.company_name else None,
            aliases=aliases,
            sector=self.sector.strip() if self.sector else None,
            industry=self.industry.strip() if self.industry else None,
            active_from=self.active_from,
            active_to=self.active_to,
            is_active=self.is_active,
        )


@dataclass(frozen=True)
class PriceBarRecord:
    symbol: str
    interval: str
    bar_at: datetime
    open: float
    high: float
    low: float
    close: float
    source: str
    previous_close: float | None = None
    adjusted_open: float | None = None
    adjusted_high: float | None = None
    adjusted_low: float | None = None
    adjusted_close: float | None = None
    volume: float | None = None
    turnover: float | None = None
    delivery_quantity: float | None = None
    delivery_percent: float | None = None
    ohlc_source_rank: int = 0
    volume_source_rank: int = 0
    delivery_source_rank: int = 0
    is_provisional: bool = False
    quality_flags: tuple[str, ...] = ()
    source_record_id: str | None = None
    fetched_at: datetime = field(default_factory=utc_now)
    available_at: datetime = field(default_factory=utc_now)
    raw_payload_id: str | None = None
    parser_version: str = "1"
    parse_warnings: tuple[Any, ...] = ()

    def validated(self) -> "PriceBarRecord":
        import math

        values = (self.open, self.high, self.low, self.close)
        if any(value is None or not math.isfinite(float(value)) for value in values):
            raise ValueError("price_bars require finite open, high, low, and close values")
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("price bar high is below another OHLC value")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("price bar low is above another OHLC value")
        if self.volume is not None and self.volume < 0:
            raise ValueError("price bar volume cannot be negative")
        if self.delivery_percent is not None and not 0 <= self.delivery_percent <= 100:
            raise ValueError("delivery_percent must be between 0 and 100")
        if self.interval.strip().lower() not in {"1d", "day", "daily"}:
            raise ValueError("the initial India store accepts only daily price bars")
        if not self.source.strip():
            raise ValueError("price bar source is required")
        return PriceBarRecord(
            **{
                **self.__dict__,
                "symbol": self.symbol.strip().upper(),
                "interval": "1d",
                "bar_at": ensure_utc(self.bar_at),
                "source": self.source.strip().lower(),
                "fetched_at": ensure_utc(self.fetched_at),
                "available_at": ensure_utc(self.available_at),
                "quality_flags": tuple(sorted(set(self.quality_flags))),
            }
        )


def _symbol(value: str) -> str:
    normalized = value.strip().upper().removesuffix(".NS")
    if not normalized:
        raise ValueError("symbol is required")
    return normalized


@dataclass(frozen=True)
class ProvenanceRecord:
    source: str = "indianapi"
    source_record_id: str | None = None
    fetched_at: datetime = field(default_factory=utc_now)
    available_at: datetime = field(default_factory=utc_now)
    raw_payload_id: str | None = None
    parser_version: str = "1"
    parse_warnings: tuple[Any, ...] = ()

    def provenance(self) -> dict[str, Any]:
        return {
            "source": self.source.strip().lower(),
            "source_record_id": self.source_record_id,
            "fetched_at": ensure_utc(self.fetched_at),
            "available_at": ensure_utc(self.available_at),
            "raw_payload_id": self.raw_payload_id,
            "parser_version": self.parser_version,
            "parse_warnings": list(self.parse_warnings),
        }


@dataclass(frozen=True)
class LiveQuoteRecord(ProvenanceRecord):
    symbol: str = ""
    observed_at: datetime = field(default_factory=utc_now)
    source_timestamp: datetime | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    provider_close: float | None = None
    ltp: float | None = None
    change: float | None = None
    change_percent: float | None = None
    volume: float | None = None
    depth: dict[str, Any] = field(default_factory=dict)

    def normalized(self) -> "LiveQuoteRecord":
        return LiveQuoteRecord(
            **{
                **self.__dict__,
                "symbol": _symbol(self.symbol),
                "observed_at": ensure_utc(self.observed_at),
                "source_timestamp": ensure_utc(self.source_timestamp) if self.source_timestamp else None,
                "fetched_at": ensure_utc(self.fetched_at),
                "available_at": ensure_utc(self.available_at),
                "source": self.source.strip().lower(),
            }
        )


@dataclass(frozen=True)
class HistoricalSeriesRecord(ProvenanceRecord):
    symbol: str = ""
    metric: str = ""
    observation_date: date = field(default_factory=lambda: utc_now().date())
    value: float | None = None
    frequency: str = "daily"
    unit: str | None = None


@dataclass(frozen=True)
class CompanySnapshotRecord(ProvenanceRecord):
    symbol: str = ""
    observed_at: datetime = field(default_factory=utc_now)
    currency: str = "INR"
    profile: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    analyst_view: dict[str, Any] = field(default_factory=dict)
    vendor_labels: dict[str, Any] = field(default_factory=dict)
    market_cap: float | None = None
    pe_ratio: float | None = None
    pb_ratio: float | None = None
    eps: float | None = None
    dividend_yield: float | None = None
    roe: float | None = None
    debt_to_equity: float | None = None


@dataclass(frozen=True)
class FinancialPeriodRecord(ProvenanceRecord):
    symbol: str = ""
    statement: str = "income"
    period_end: date = field(default_factory=lambda: utc_now().date())
    period_type: str = "annual"
    fiscal_year: str | None = None
    currency: str = "INR"
    scale: float = 1.0
    line_items: dict[str, Any] = field(default_factory=dict)
    availability_is_estimated: bool = False


@dataclass(frozen=True)
class ShareholdingRecord(ProvenanceRecord):
    symbol: str = ""
    period_end: date = field(default_factory=lambda: utc_now().date())
    holder_class: str = ""
    percentage: float | None = None
    pledged_percentage: float | None = None
    availability_is_estimated: bool = False


@dataclass(frozen=True)
class EvidenceRecord(ProvenanceRecord):
    id: str = ""
    symbol: str = ""
    kind: str = "announcement"
    published_at: datetime = field(default_factory=utc_now)
    first_seen_at: datetime = field(default_factory=utc_now)
    title: str = ""
    body: str = ""
    canonical_url: str = ""
    category: str = ""
    call_date: date | None = None
    speakers: tuple[Any, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class IndexLevelRecord(ProvenanceRecord):
    index_code: str = ""
    observed_at: datetime = field(default_factory=utc_now)
    value: float = 0.0
    change: float | None = None
    change_percent: float | None = None
    exchange: str = "NSE"


@dataclass(frozen=True)
class IndexBarRecord(ProvenanceRecord):
    index_code: str = ""
    session_date: date = field(default_factory=lambda: utc_now().date())
    open: float = 0.0
    high: float = 0.0
    low: float = 0.0
    close: float = 0.0
    previous_close: float | None = None
    volume: float | None = None
    turnover: float | None = None
    exchange: str = "NSE"
    source_rank: int = 100
    is_provisional: bool = False
    quality_flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class MacroObservationRecord(ProvenanceRecord):
    series_code: str = ""
    observed_at: datetime = field(default_factory=utc_now)
    value: float = 0.0
    unit: str = "percent"
    frequency: str = "daily"


@dataclass(frozen=True)
class AnalystRecord(ProvenanceRecord):
    id: str = ""
    symbol: str = ""
    measure: str = ""
    snapshot_date: date = field(default_factory=lambda: utc_now().date())
    value: float | None = None
    unit: str | None = None
    provider_age: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MarketMoverRecord(ProvenanceRecord):
    id: str = ""
    list_kind: str = ""
    observed_at: datetime = field(default_factory=utc_now)
    symbol: str = ""
    rank: int | None = None
    price: float | None = None
    change: float | None = None
    change_percent: float | None = None
    volume: float | None = None
    vendor_labels: dict[str, Any] = field(default_factory=dict)


__all__ = [
    "AnalystRecord", "CompanySnapshotRecord", "EvidenceRecord", "FinancialPeriodRecord",
    "HistoricalSeriesRecord", "IndexBarRecord", "IndexLevelRecord", "LiveQuoteRecord",
    "MacroObservationRecord", "MarketMoverRecord",
    "PriceBarRecord", "ProvenanceRecord", "ShareholdingRecord", "SymbolRecord",
]
