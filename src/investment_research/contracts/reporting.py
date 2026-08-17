"""Typed presentation models shared by retail PDF and API/UI surfaces."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Literal

# The three progressive view versions are re-exported deliberately: every
# renderer reads its view version from the view module it renders, and
# `tests/test_contract_versions.py` asserts the alias equals the constant so the
# two spellings cannot drift. `REPORT_VIEW_VERSION` is used directly below.
from investment_research.contracts.versions import (  # noqa: F401
    CAPITAL_RETURNS_REPORT_VIEW_VERSION,
    LONG_TERM_REPORT_VIEW_VERSION,
    REPORT_VIEW_VERSION,
    VALUATION_REPORT_VIEW_VERSION,
)

if TYPE_CHECKING:
    # Annotation-only. The three display-only result types are defined beside
    # the engines that compute them, and contracts/ performs no I/O and imports
    # no analysis at runtime — so the view can name them without the type
    # package depending on the analytics package. Relocating the dataclasses
    # themselves into contracts/ is a larger move than the boundary needs.
    from investment_research.analysis.capital_returns import CapitalReturnsAnalysis
    from investment_research.analysis.long_term import LongTermAnalysis
    from investment_research.analysis.valuation import ValuationAnalysis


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
    raw_value: float | None = None
    formatted_value: str = "Not available"
    unit: str = "number"
    peer_median_raw: float | None = None
    peer_median_formatted: str = "Not available"
    peer_count: int = 0
    model_direction: Literal["higher", "lower", "conditional", "unknown"] = "unknown"
    absolute_health_status: Literal[
        "healthy", "caution", "context_dependent", "implausible", "unavailable"
    ] = "unavailable"
    absolute_health_note: str = ""
    plausibility_note: str = ""
    caveat: str = ""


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
class PriceFactsView:
    last_price: float | None = None
    market_cap: float | None = None
    fifty_two_week_low: float | None = None
    fifty_two_week_high: float | None = None
    return_1y: float | None = None
    return_3y: float | None = None
    return_5y: float | None = None
    benchmark_return_1y: float | None = None
    benchmark_return_3y: float | None = None
    benchmark_return_5y: float | None = None
    excess_return_1y: float | None = None
    excess_return_3y: float | None = None
    excess_return_5y: float | None = None
    drawdown_from_five_year_high: float | None = None
    price_basis: Literal["adjusted_close", "raw_close", "unavailable"] = "unavailable"
    return_kind: str = "Return unavailable"
    as_of_date: str = ""
    source: str = ""
    benchmark_source: str = ""
    availability_status: Literal["available", "partial", "unavailable"] = "unavailable"
    note: str = ""


@dataclass(frozen=True)
class RevenueMixRowView:
    segment: str
    revenue: float | None = None
    share: float | None = None
    period: str = ""
    source: str = ""


@dataclass(frozen=True)
class BusinessProfileView:
    description: str = "Business description not available from the stored sources."
    description_source: str = ""
    description_period: str = ""
    revenue_mix: list[RevenueMixRowView] = field(default_factory=list)
    availability_status: Literal["available", "partial", "unavailable"] = "unavailable"
    revenue_mix_note: str = "Revenue mix was not available from the stored sources."


@dataclass(frozen=True)
class FinancialTrendRowView:
    period: str
    revenue: float | None = None
    operating_margin: float | None = None
    ebitda_margin: float | None = None
    net_income: float | None = None
    free_cash_flow: float | None = None
    debt_to_equity: float | None = None
    roe: float | None = None


@dataclass(frozen=True)
class FinancialTrendsView:
    rows: list[FinancialTrendRowView] = field(default_factory=list)
    currency: str = ""
    scale: float = 1.0
    scale_label: str = "reported currency units"
    source: str = ""
    availability_status: Literal["available", "partial", "unavailable"] = "unavailable"
    note: str = ""


@dataclass(frozen=True)
class RecentDevelopmentView:
    category: str
    headline: str
    summary: str
    source: str
    published: str
    url: str = ""
    entity_relevant: bool = True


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
    sources_screened: int = 0
    sources_used: int = 0
    score_steps: list[ScoreStepView] = field(default_factory=list)
    boundary_text: str = ""
    callouts: list[CalloutView] = field(default_factory=list)
    caution_points: list[str] = field(default_factory=list)
    price_facts: PriceFactsView = field(default_factory=PriceFactsView)
    business_profile: BusinessProfileView = field(default_factory=BusinessProfileView)
    financial_trends: FinancialTrendsView = field(default_factory=FinancialTrendsView)
    recent_developments: list[RecentDevelopmentView] = field(default_factory=list)
    recent_developments_note: str = (
        "Recent developments provide context and are a bounded modifier; they do not replace "
        "the long-term financial and valuation analysis."
    )
    capital_returns: CapitalReturnsAnalysis | None = None
    valuation: ValuationAnalysis | None = None
    long_term_analysis: LongTermAnalysis | None = None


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
    sources_screened: int = 0
    sources_used: int = 0
    method_disclosure: str = (
        "This relative research score includes financial, recent-news, market, and "
        "ownership inputs. It is not an estimate of fair value or a personalised recommendation."
    )
    stocks: list[RetailStockView] = field(default_factory=list)
    unavailable_stocks: list[UnavailableStockView] = field(default_factory=list)
    view_version: str = REPORT_VIEW_VERSION

    @property
    def requested_count(self) -> int:
        return len(self.stocks) + len(self.unavailable_stocks)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        for stock in payload.get("stocks", []):
            if stock.get("capital_returns") is None:
                stock.pop("capital_returns", None)
            if stock.get("valuation") is None:
                stock.pop("valuation", None)
            if stock.get("long_term_analysis") is None:
                stock.pop("long_term_analysis", None)
        return payload
