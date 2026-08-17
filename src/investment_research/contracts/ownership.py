"""Validated records for ownership snapshots, deals, and regulatory filings."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Protocol


def _iso_date(value: str | date | datetime, field_name: str) -> str:
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip()[:10]).date()
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field_name} must be an ISO date") from exc
    return parsed.isoformat()


def _timestamp(value: str | datetime | None = None) -> str:
    if value is None:
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    if isinstance(value, datetime):
        resolved = value
    else:
        try:
            resolved = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("ingested_at must be an ISO timestamp") from exc
    if resolved.tzinfo is None:
        resolved = resolved.replace(tzinfo=timezone.utc)
    return resolved.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _ticker(value: str) -> str:
    cleaned = str(value or "").strip().upper()
    if not cleaned:
        raise ValueError("ticker must not be empty")
    return cleaned


def _percentage(value: Any, field_name: str) -> float | None:
    if value in (None, "", "-"):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be numeric") from exc
    if parsed != parsed or not 0.0 <= parsed <= 100.0:
        raise ValueError(f"{field_name} must be between 0 and 100")
    return parsed


def _non_negative(value: Any, field_name: str, *, allow_zero: bool = True) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be numeric") from exc
    minimum_ok = parsed >= 0 if allow_zero else parsed > 0
    if parsed != parsed or not minimum_ok:
        comparator = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field_name} must be {comparator}")
    return parsed


@dataclass(frozen=True)
class OwnershipSnapshot:
    """Quarterly ownership facts, available only from ``filing_date`` onward."""

    ticker: str
    market: str
    as_of_date: str
    filing_date: str
    promoter_pct: float | None = None
    promoter_pledged_pct: float | None = None
    fii_pct: float | None = None
    dii_pct: float | None = None
    mf_pct: float | None = None
    public_pct: float | None = None
    institutional_pct: float | None = None
    source: str = ""
    source_document_url: str = ""
    ingested_at: str = field(default_factory=_timestamp)

    def __post_init__(self) -> None:
        object.__setattr__(self, "ticker", _ticker(self.ticker))
        object.__setattr__(self, "market", str(self.market or "").strip().upper())
        object.__setattr__(self, "as_of_date", _iso_date(self.as_of_date, "as_of_date"))
        object.__setattr__(self, "filing_date", _iso_date(self.filing_date, "filing_date"))
        if self.filing_date < self.as_of_date:
            raise ValueError("filing_date cannot precede the ownership as_of_date")
        for name in (
            "promoter_pct",
            "promoter_pledged_pct",
            "fii_pct",
            "dii_pct",
            "mf_pct",
            "public_pct",
            "institutional_pct",
        ):
            object.__setattr__(self, name, _percentage(getattr(self, name), name))
        object.__setattr__(self, "source", str(self.source or "").strip())
        object.__setattr__(self, "source_document_url", str(self.source_document_url or "").strip())
        object.__setattr__(self, "ingested_at", _timestamp(self.ingested_at))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DealEvent:
    """One exchange-disclosed bulk or block deal with an explicit side."""

    source_id: str
    ticker: str
    trade_date: str
    client_name: str
    buy_sell: str
    quantity: float
    price: float
    deal_type: str
    exchange: str = "NSE"
    source: str = "nse"
    source_document_url: str = ""
    ingested_at: str = field(default_factory=_timestamp)

    def __post_init__(self) -> None:
        if not str(self.source_id or "").strip():
            raise ValueError("source_id must not be empty")
        object.__setattr__(self, "ticker", _ticker(self.ticker))
        object.__setattr__(self, "trade_date", _iso_date(self.trade_date, "trade_date"))
        side = str(self.buy_sell or "").strip().upper()
        side = {"BUY": "BUY", "B": "BUY", "SELL": "SELL", "S": "SELL"}.get(side, side)
        if side not in {"BUY", "SELL"}:
            raise ValueError("buy_sell must be BUY or SELL")
        object.__setattr__(self, "buy_sell", side)
        object.__setattr__(self, "quantity", _non_negative(self.quantity, "quantity", allow_zero=False))
        object.__setattr__(self, "price", _non_negative(self.price, "price"))
        deal_type = str(self.deal_type or "").strip().upper()
        if deal_type not in {"BULK", "BLOCK"}:
            raise ValueError("deal_type must be BULK or BLOCK")
        object.__setattr__(self, "deal_type", deal_type)
        object.__setattr__(self, "ingested_at", _timestamp(self.ingested_at))

    @property
    def signed_quantity(self) -> float:
        return self.quantity if self.buy_sell == "BUY" else -self.quantity

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class InsiderTransaction:
    """A normalized SEC Form 4 or NSE Regulation 7(2) transaction."""

    source_id: str
    ticker: str
    transaction_date: str
    filing_date: str
    insider_name: str
    role: str
    transaction_code: str
    shares: float
    acquisition_disposition: str
    price: float | None = None
    shares_after: float | None = None
    source: str = "sec_form4"
    source_document_url: str = ""
    ingested_at: str = field(default_factory=_timestamp)

    def __post_init__(self) -> None:
        if not str(self.source_id or "").strip():
            raise ValueError("source_id must not be empty")
        object.__setattr__(self, "ticker", _ticker(self.ticker))
        object.__setattr__(self, "transaction_date", _iso_date(self.transaction_date, "transaction_date"))
        object.__setattr__(self, "filing_date", _iso_date(self.filing_date, "filing_date"))
        side = str(self.acquisition_disposition or "").strip().upper()
        if side not in {"A", "D"}:
            raise ValueError("acquisition_disposition must be A or D")
        object.__setattr__(self, "acquisition_disposition", side)
        object.__setattr__(self, "shares", _non_negative(self.shares, "shares", allow_zero=False))
        if self.price is not None:
            object.__setattr__(self, "price", _non_negative(self.price, "price"))
        if self.shares_after is not None:
            object.__setattr__(self, "shares_after", _non_negative(self.shares_after, "shares_after"))
        object.__setattr__(self, "ingested_at", _timestamp(self.ingested_at))

    @property
    def signed_shares(self) -> float:
        return self.shares if self.acquisition_disposition == "A" else -self.shares

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class InstitutionalHolding:
    """One 13F manager holding, keyed by report and CUSIP/ticker."""

    source_id: str
    ticker: str
    as_of_date: str
    filing_date: str
    institution_name: str
    manager_cik: str
    cusip: str
    shares: float
    value_usd: float
    source: str = "sec_13f"
    source_document_url: str = ""
    ingested_at: str = field(default_factory=_timestamp)

    def __post_init__(self) -> None:
        if not str(self.source_id or "").strip():
            raise ValueError("source_id must not be empty")
        object.__setattr__(self, "ticker", _ticker(self.ticker))
        object.__setattr__(self, "as_of_date", _iso_date(self.as_of_date, "as_of_date"))
        object.__setattr__(self, "filing_date", _iso_date(self.filing_date, "filing_date"))
        if self.filing_date < self.as_of_date:
            raise ValueError("filing_date cannot precede the holding as_of_date")
        object.__setattr__(self, "shares", _non_negative(self.shares, "shares"))
        object.__setattr__(self, "value_usd", _non_negative(self.value_usd, "value_usd"))
        object.__setattr__(self, "ingested_at", _timestamp(self.ingested_at))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class OwnershipEvidenceReader(Protocol):
    """Point-in-time read surface the ownership analysis depends on.

    The analysis layer needs to *read* ownership evidence as of a decision
    date; it must not know how that evidence is stored. Declaring the three
    methods it actually uses lets the concrete store stay in the data plane
    while the signal computation stays market- and storage-neutral.

    Every method applies the decision date as an availability gate, so a
    filing that was not public on that date is never returned.
    """

    def ownership_history(
        self,
        ticker: str,
        decision_date: str | date | datetime,
        *,
        limit: int = 8,
    ) -> list[OwnershipSnapshot]:
        """Snapshots available on or before the decision date, newest first."""

    def recent_deals(
        self,
        ticker: str,
        decision_date: str | date | datetime,
        *,
        lookback_days: int = 30,
    ) -> list[DealEvent]:
        """Bulk/block deals disclosed within the lookback window."""

    def recent_insider_transactions(
        self,
        ticker: str,
        decision_date: str | date | datetime,
        *,
        lookback_days: int = 90,
    ) -> list[InsiderTransaction]:
        """Insider transactions disclosed within the lookback window."""

    def point_in_time_evidence(
        self,
        ticker: str,
        decision_date: str | date | datetime,
        *,
        ownership_limit: int = 32,
        deal_lookback_days: int = 30,
        insider_lookback_days: int = 90,
        institutional_limit: int = 100_000,
    ) -> dict[str, list[Any]]:
        """All four evidence kinds for one ticker, read in a single pass.

        The panel builders read hundreds of thousands of ticker/date pairs, so
        they need the batched form rather than four separate calls. It carries
        the same availability predicates as the methods above.
        """


@dataclass(frozen=True)
class OwnershipRiskOverlay:
    """Bounded, as-of ownership context attached to a run.

    It is deliberately *not* a model feature: the fields are evidence a report
    and the combiner may read, and they are never fed to the ranker.

    This type lives in `contracts/` because it crosses four layers — computed
    in `analysis/ownership/signals.py`, persisted and replayed through
    `pipeline/`, produced from operator imports by `data/imports/store.py`, and
    projected from the canonical India store by `data/projection/`. Two of
    those are below `analysis/`, so leaving the dataclass there forced the data
    plane to import the analysis layer to name its own return type.
    """

    ticker: str
    decision_date: str
    latest_as_of_date: str | None = None
    latest_filing_date: str | None = None
    promoter_pct: float | None = None
    promoter_holding_change_qoq: float | None = None
    promoter_pledge_pct: float | None = None
    promoter_pledge_change_qoq: float | None = None
    net_bulk_deal_flow_30d: float | None = None
    bulk_deal_count_30d: int = 0
    insider_net_buy_90d: float | None = None
    insider_transaction_count_90d: int = 0
    evidence_urls: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    @property
    def has_evidence(self) -> bool:
        return any(
            value is not None
            for value in (
                self.promoter_pct,
                self.promoter_holding_change_qoq,
                self.promoter_pledge_pct,
                self.net_bulk_deal_flow_30d,
                self.insider_net_buy_90d,
            )
        )

    def to_dict(self) -> dict:
        return asdict(self)