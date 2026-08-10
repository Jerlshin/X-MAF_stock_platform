"""Typed presentation models shared by retail PDF and API/UI surfaces."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


ReportAudience = Literal["retail", "analyst"]


def normalize_report_audience(value: str | None) -> ReportAudience:
    normalized = str(value or "retail").strip().lower()
    if normalized not in {"retail", "analyst"}:
        raise ValueError("report_audience must be 'retail' or 'analyst'")
    return normalized  # type: ignore[return-value]


@dataclass(frozen=True)
class CalloutView:
    kind: Literal["caution", "key", "positive", "context"]
    icon: str
    title: str
    body: str


@dataclass(frozen=True)
class MetricView:
    key: str
    plain_name: str
    technical_name: str
    value: str
    meaning: str
    interpretation: str
    peer_text: str
    impact: Literal["positive", "negative", "neutral"]


@dataclass(frozen=True)
class SourceLinkView:
    title: str
    source: str
    published: str
    url: str


@dataclass(frozen=True)
class ScoreStepView:
    key: str
    label: str
    points: float
    explanation: str


@dataclass(frozen=True)
class RetailStockView:
    ticker: str
    sector: str
    industry: str
    score: float
    score_text: str
    system_view: str
    confidence_label: str
    confidence_explanation: str
    evidence_sufficiency: float | None
    signal_agreement: float | None
    summary: str
    statement_note: str
    peer_note: str
    metrics: list[MetricView] = field(default_factory=list)
    sentiment_score: float | None = None
    sentiment_label: str = "Not enough recent news evidence"
    sentiment_explanation: str = ""
    news_points: list[str] = field(default_factory=list)
    source_links: list[SourceLinkView] = field(default_factory=list)
    source_count: int = 0
    score_steps: list[ScoreStepView] = field(default_factory=list)
    boundary_text: str = ""
    callouts: list[CalloutView] = field(default_factory=list)
    caution_points: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class UnavailableStockView:
    """A requested ticker the run could not score.

    These are deliberately kept out of :attr:`RetailRunView.stocks`. A ticker
    with no fundamental output has no score, and rendering it in the scored
    table as ``0.0`` reads to a user as "this company is terrible" rather than
    "we have no data on this company" - two very different statements.
    """

    ticker: str
    reason: str          # plain language, safe to show a retail reader
    detail: str = ""     # technical status/error text, appendix only


@dataclass(frozen=True)
class RetailRunView:
    run_id: str
    as_of_date: str
    market: str
    horizon: str
    horizon_label: str
    market_label: str
    market_summary: str
    source_count: int
    stocks: list[RetailStockView] = field(default_factory=list)
    unavailable_stocks: list[UnavailableStockView] = field(default_factory=list)

    @property
    def requested_count(self) -> int:
        return len(self.stocks) + len(self.unavailable_stocks)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

