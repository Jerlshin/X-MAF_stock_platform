"""Display-only moat, governance, thesis, and section-evidence policy."""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping
from urllib.parse import urlparse

from investment_research.orchestration.reports.capital_returns import CapitalReturnsAnalysis
from investment_research.orchestration.reports.valuation import ValuationAnalysis


from investment_research.contracts.versions import LONG_TERM_ANALYSIS_POLICY_VERSION

Availability = Literal["available", "partial", "unavailable", "not_applicable"]


@dataclass(frozen=True)
class SectionEvidence:
    key: str
    title: str
    status: Availability
    as_of_date: str = ""
    source: str = ""
    note: str = ""


@dataclass(frozen=True)
class MoatProxyComponent:
    key: str
    label: str
    status: Availability
    value: float | None = None
    unit: str = "number"
    assessment: str = "Unavailable"
    periods: int = 0
    scored: bool = False
    score_points: int = 0
    note: str = ""


@dataclass(frozen=True)
class MoatProxyAnalysis:
    status: Availability
    label: str = "Proxy unavailable"
    score: int | None = None
    components: list[MoatProxyComponent] = field(default_factory=list)
    note: str = (
        "This is a quantitative proxy from reported evidence, not an analyst judgement "
        "or proof of a durable competitive advantage."
    )


@dataclass(frozen=True)
class GovernanceAnalysis:
    status: Availability
    as_of_date: str = ""
    filing_date: str = ""
    promoter_holding: float | None = None
    promoter_holding_change_qoq: float | None = None
    promoter_pledge: float | None = None
    promoter_pledge_change_qoq: float | None = None
    pledge_risk: str = "Unavailable"
    net_bulk_deal_flow_30d: float | None = None
    bulk_deal_count_30d: int = 0
    insider_net_buy_90d: float | None = None
    insider_transaction_count_90d: int = 0
    source_urls: list[str] = field(default_factory=list)
    related_party_transactions_status: str = "Unavailable pending a validated PIT source and parser."
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ThesisDriver:
    key: str
    label: str
    current_value: float | None
    unit: str
    evidence_period: str
    base_condition: str
    bull_condition: str
    bear_condition: str


@dataclass(frozen=True)
class ThesisScenario:
    name: Literal["bear", "base", "bull"]
    summary: str
    measurable_conditions: list[str] = field(default_factory=list)
    fair_value_per_share: float | None = None


@dataclass(frozen=True)
class ThesisAnalysis:
    status: Availability
    one_line_thesis: str = "A measurable thesis could not be formed from the stored evidence."
    drivers: list[ThesisDriver] = field(default_factory=list)
    scenarios: list[ThesisScenario] = field(default_factory=list)
    falsifiers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class LongTermAnalysis:
    policy_version: str = LONG_TERM_ANALYSIS_POLICY_VERSION
    moat_proxy: MoatProxyAnalysis = field(
        default_factory=lambda: MoatProxyAnalysis(status="unavailable")
    )
    governance: GovernanceAnalysis = field(
        default_factory=lambda: GovernanceAnalysis(status="unavailable")
    )
    thesis: ThesisAnalysis = field(
        default_factory=lambda: ThesisAnalysis(status="unavailable")
    )
    section_evidence: list[SectionEvidence] = field(default_factory=list)


def _field(payload: Any, name: str, default: Any = None) -> Any:
    if isinstance(payload, Mapping):
        return payload.get(name, default)
    return getattr(payload, name, default)


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _series(snapshot: Any, key: str) -> dict[str, float]:
    derived = _field(snapshot, "derived_metrics", {}) or {}
    raw = derived.get(key) if isinstance(derived, Mapping) else None
    if not isinstance(raw, Mapping):
        return {}
    result: dict[str, float] = {}
    for period, value in raw.items():
        parsed = _number(value)
        if parsed is not None:
            result[str(period)[:10]] = parsed
    return result


def _cagr(series: dict[str, float]) -> float | None:
    values = [value for _period, value in sorted(series.items())]
    if len(values) < 3 or values[0] <= 0 or values[-1] <= 0:
        return None
    return (values[-1] / values[0]) ** (1.0 / (len(values) - 1)) - 1.0


def _http_url(value: Any) -> str:
    text = str(value or "").strip()
    parsed = urlparse(text)
    return text if parsed.scheme in {"http", "https"} and parsed.netloc else ""


def _moat_proxy(snapshot: Any, capital: CapitalReturnsAnalysis) -> MoatProxyAnalysis:
    if capital.status == "not_applicable":
        return MoatProxyAnalysis(
            status="not_applicable",
            note=(
                "The industrial-company moat proxy is not applied to financial-sector balance "
                "sheets; a separately validated financial-sector method is required."
            ),
        )

    components: list[MoatProxyComponent] = []
    spread = capital.roic_wacc_spread_low
    if spread is None:
        components.append(MoatProxyComponent(
            key="roic_wacc_spread", label="ROIC above cost of capital", status="unavailable",
            unit="percent", note="A usable ROIC and sector WACC range were not both available.",
        ))
    else:
        points = 2 if spread >= 0.05 else 1 if spread > 0 else 0 if spread >= -0.02 else -2
        assessment = (
            "Wide positive spread" if points == 2 else
            "Positive spread" if points == 1 else
            "Near cost of capital" if points == 0 else
            "Below cost of capital"
        )
        components.append(MoatProxyComponent(
            key="roic_wacc_spread", label="ROIC above cost of capital", status="available",
            value=spread, unit="percent", assessment=assessment,
            periods=capital.roic_years, scored=True, score_points=points,
            note="Uses the conservative end of the ROIC-WACC spread range.",
        ))

    stability_points = {
        "Stable": 2,
        "Variable": 0,
        "Unstable": -1,
    }.get(capital.stability_label)
    components.append(MoatProxyComponent(
        key="roic_stability", label="ROIC stability",
        status="available" if stability_points is not None else "unavailable",
        value=capital.roic_standard_deviation, unit="percent",
        assessment=capital.stability_label,
        periods=capital.roic_years,
        scored=stability_points is not None,
        score_points=stability_points or 0,
        note="Stability is based on reported annual ROIC observations.",
    ))

    revenue = _series(snapshot, "annual_revenue")
    operating = _series(snapshot, "annual_operating_income")
    margins = [
        operating[period] / revenue[period]
        for period in sorted(set(revenue) & set(operating))
        if revenue[period] > 0
    ]
    if len(margins) >= 3 and abs(statistics.fmean(margins)) > 1e-12:
        dispersion = statistics.pstdev(margins) / abs(statistics.fmean(margins))
        points = 2 if dispersion <= 0.15 and len(margins) >= 5 else 1 if dispersion <= 0.30 else -1
        components.append(MoatProxyComponent(
            key="operating_margin_persistence", label="Operating-margin persistence",
            status="available", value=dispersion, unit="coefficient",
            assessment="Persistent" if points == 2 else "Moderately persistent" if points == 1 else "Variable",
            periods=len(margins), scored=True, score_points=points,
            note="Measured as annual operating-margin dispersion relative to its mean.",
        ))
    else:
        components.append(MoatProxyComponent(
            key="operating_margin_persistence", label="Operating-margin persistence",
            status="unavailable", periods=len(margins),
            note="At least three valid annual revenue and operating-income observations are required.",
        ))

    capex = _series(snapshot, "annual_capex")
    intensities = [
        abs(capex[period]) / revenue[period]
        for period in sorted(set(capex) & set(revenue))[-5:]
        if revenue[period] > 0
    ]
    components.append(MoatProxyComponent(
        key="capex_intensity", label="Capital-expenditure intensity",
        status="available" if intensities else "unavailable",
        value=statistics.median(intensities) if intensities else None,
        unit="percent", assessment="Context only" if intensities else "Unavailable",
        periods=len(intensities), scored=False,
        note="Shown as context and not scored because capital intensity is sector-dependent.",
    ))
    components.append(MoatProxyComponent(
        key="market_share", label="Sourced market-share evidence", status="unavailable",
        note="No validated numeric market-share series was available from the stored PIT sources.",
    ))

    scored_components = [component for component in components if component.scored]
    total = sum(component.score_points for component in scored_components)
    if not scored_components:
        return MoatProxyAnalysis(status="unavailable", components=components)
    label = "Strong proxy" if total >= 5 else "Moderate proxy" if total >= 2 else "Mixed proxy" if total >= 0 else "Weak proxy"
    status: Availability = "available" if len(scored_components) == 3 else "partial"
    return MoatProxyAnalysis(status=status, label=label, score=total, components=components)


def _governance(ownership: Any, *, as_of_date: str) -> GovernanceAnalysis:
    if ownership is None:
        return GovernanceAnalysis(
            status="unavailable",
            as_of_date=as_of_date,
            notes=[
                "No point-in-time filed ownership evidence was loaded; governance made no score adjustment.",
                "Promoter-holding direction remains unscored until separately validated.",
            ],
        )
    promoter = _number(_field(ownership, "promoter_pct"))
    promoter_change = _number(_field(ownership, "promoter_holding_change_qoq"))
    pledge = _number(_field(ownership, "promoter_pledge_pct"))
    pledge_change = _number(_field(ownership, "promoter_pledge_change_qoq"))
    deal_flow = _number(_field(ownership, "net_bulk_deal_flow_30d"))
    insider_flow = _number(_field(ownership, "insider_net_buy_90d"))
    has_evidence = any(value is not None for value in (promoter, promoter_change, pledge, pledge_change, deal_flow, insider_flow))
    if pledge is None:
        pledge_risk = "Unavailable"
    elif pledge >= 50.0:
        pledge_risk = "Critical"
    elif pledge >= 25.0:
        pledge_risk = "High"
    elif pledge > 0.0:
        pledge_risk = "Present"
    else:
        pledge_risk = "None reported"
    urls = sorted({url for value in list(_field(ownership, "evidence_urls", []) or []) if (url := _http_url(value))})
    return GovernanceAnalysis(
        status="available" if has_evidence and promoter is not None and pledge is not None else "partial" if has_evidence else "unavailable",
        as_of_date=str(_field(ownership, "latest_as_of_date", as_of_date) or as_of_date),
        filing_date=str(_field(ownership, "latest_filing_date", "") or ""),
        promoter_holding=promoter,
        promoter_holding_change_qoq=promoter_change,
        promoter_pledge=pledge,
        promoter_pledge_change_qoq=pledge_change,
        pledge_risk=pledge_risk,
        net_bulk_deal_flow_30d=deal_flow,
        bulk_deal_count_30d=int(_field(ownership, "bulk_deal_count_30d", 0) or 0),
        insider_net_buy_90d=insider_flow,
        insider_transaction_count_90d=int(_field(ownership, "insider_transaction_count_90d", 0) or 0),
        source_urls=urls,
        notes=[
            "Promoter-holding direction is disclosed but unscored; only the validated bounded pledge policy can affect the relative score.",
            "Absence of filed deals in the bounded lookback is not evidence that no governance risk exists.",
        ],
    )


def _thesis(
    snapshot: Any,
    capital: CapitalReturnsAnalysis,
    valuation: ValuationAnalysis,
) -> ThesisAnalysis:
    revenue = _series(snapshot, "annual_revenue")
    fcf = _series(snapshot, "annual_free_cash_flow")
    operating = _series(snapshot, "annual_operating_income")
    revenue_growth = _cagr(revenue)
    fcf_growth = _cagr(fcf)
    periods = sorted(set(revenue) | set(fcf) | set(operating))
    latest_period = periods[-1] if periods else ""
    drivers: list[ThesisDriver] = []
    if capital.roic_wacc_spread_low is not None:
        spread = capital.roic_wacc_spread_low
        drivers.append(ThesisDriver(
            key="roic_wacc_spread", label="Value creation spread",
            current_value=spread, unit="percent", evidence_period=latest_period,
            base_condition="Average ROIC remains above the upper sector WACC bound.",
            bull_condition="Average ROIC exceeds the upper WACC bound by at least 5 percentage points.",
            bear_condition="Average ROIC falls to or below the upper WACC bound.",
        ))
    if revenue_growth is not None:
        drivers.append(ThesisDriver(
            key="annual_revenue_cagr", label="Annual revenue growth",
            current_value=revenue_growth, unit="percent", evidence_period=latest_period,
            base_condition=f"Revenue growth remains near the reported {revenue_growth:.1%} annual rate.",
            bull_condition=f"Revenue growth exceeds {max(0.0, revenue_growth + 0.02):.1%} without margin erosion.",
            bear_condition="Annual revenue growth is zero or negative.",
        ))
    if fcf_growth is not None:
        drivers.append(ThesisDriver(
            key="annual_fcf_cagr", label="Annual free-cash-flow growth",
            current_value=fcf_growth, unit="percent", evidence_period=latest_period,
            base_condition=f"Free-cash-flow growth remains near the reported {fcf_growth:.1%} annual rate.",
            bull_condition=f"Free-cash-flow growth exceeds {max(0.0, fcf_growth + 0.02):.1%} while remaining positive.",
            bear_condition="Free cash flow is non-positive in two consecutive annual periods.",
        ))
    drivers = drivers[:3]

    valuation_scenarios = {scenario.name: scenario for scenario in valuation.scenarios}
    scenarios: list[ThesisScenario] = []
    for name in ("bear", "base", "bull"):
        selected_conditions = [
            getattr(driver, f"{name}_condition")
            for driver in drivers
        ]
        valuation_case = valuation_scenarios.get(name)
        summary = (
            f"{name.title()} case: " + " ".join(selected_conditions)
            if selected_conditions else
            f"{name.title()} case unavailable because measurable annual drivers were insufficient."
        )
        scenarios.append(ThesisScenario(
            name=name,  # type: ignore[arg-type]
            summary=summary,
            measurable_conditions=selected_conditions,
            fair_value_per_share=(valuation_case.fair_value_per_share if valuation_case else None),
        ))

    falsifiers: list[str] = []
    if capital.wacc_high is not None:
        falsifiers.append(
            f"Average ROIC at or below the {capital.wacc_high:.1%} upper WACC assumption for two reported years."
        )
    common = sorted(set(revenue) & set(operating))[-5:]
    margins = [operating[period] / revenue[period] for period in common if revenue[period] > 0]
    if margins:
        floor = statistics.median(margins) - 0.02
        falsifiers.append(
            f"Annual operating margin below {floor:.1%}, two percentage points under the five-year median."
        )
    falsifiers.append("Free cash flow is non-positive in two consecutive annual periods.")
    falsifiers = falsifiers[:3]

    if not drivers:
        return ThesisAnalysis(
            status="unavailable", scenarios=scenarios, falsifiers=falsifiers,
            notes=["The stored annual series did not support two measurable thesis drivers."],
        )
    if capital.roic_wacc_spread_low is None:
        spread_text = "the ROIC-versus-WACC evidence is unavailable"
    elif capital.roic_wacc_spread_low >= 0:
        spread_text = (
            "ROIC clears the conservative WACC bound by "
            f"{capital.roic_wacc_spread_low:.1%}"
        )
    else:
        spread_text = (
            "ROIC trails the conservative WACC bound by "
            f"{abs(capital.roic_wacc_spread_low):.1%}"
        )
    valuation_text = (
        f"the separate valuation view is {valuation.verdict.lower()}"
        if valuation.status == "available"
        else "valuation is withheld"
    )
    return ThesisAnalysis(
        status="available" if len(drivers) >= 2 else "partial",
        one_line_thesis=f"The measurable case rests on whether {spread_text} and reported growth persists; {valuation_text}.",
        drivers=drivers,
        scenarios=scenarios,
        falsifiers=falsifiers,
        notes=[
            "Scenarios are deterministic combinations of reported drivers and the separate valuation cases; they are not forecasts.",
            "A thesis is invalidated by evidence crossing a stated falsifier, not by a short-lived news score alone.",
        ],
    )


def _status(value: Any, *, not_applicable: bool = False) -> Availability:
    text = str(value or "unavailable").lower()
    if not_applicable or text == "not_applicable":
        return "not_applicable"
    if text in {"available", "partial", "unavailable"}:
        return text  # type: ignore[return-value]
    if text in {"insufficient", "incomplete"}:
        return "unavailable"
    return "unavailable"


def calculate_long_term_analysis(
    snapshot: Any,
    output: Any,
    ownership: Any,
    business_profile: Any,
    price_facts: Any,
    financial_trends: Any,
    recent_developments: list[Any],
    capital_returns: CapitalReturnsAnalysis,
    valuation: ValuationAnalysis,
) -> LongTermAnalysis:
    """Build the final display-only reasoning chain and evidence ledger."""

    moat = _moat_proxy(snapshot, capital_returns)
    governance = _governance(
        ownership,
        as_of_date=str(_field(snapshot, "as_of_date", "") or ""),
    )
    thesis = _thesis(snapshot, capital_returns, valuation)
    freshness = _field(snapshot, "source_freshness", {}) or {}
    statement_source = str(
        freshness.get("provider", _field(snapshot, "source_version", ""))
        if isinstance(freshness, Mapping)
        else _field(snapshot, "source_version", "")
    )
    sections = [
        SectionEvidence(
            "business", "Business and revenue mix", _status(_field(business_profile, "availability_status")),
            str(_field(business_profile, "description_period", "") or ""),
            str(_field(business_profile, "description_source", "") or ""),
            str(_field(business_profile, "revenue_mix_note", "") or ""),
        ),
        SectionEvidence(
            "price", "Price and benchmark", _status(_field(price_facts, "availability_status")),
            str(_field(price_facts, "as_of_date", "") or ""),
            str(_field(price_facts, "source", "") or ""),
            str(_field(price_facts, "note", "") or ""),
        ),
        SectionEvidence("moat", "Quantitative moat proxy", moat.status, _field(snapshot, "fiscal_period_end", ""), statement_source, moat.note),
        SectionEvidence("capital_returns", "Returns on capital", _status(capital_returns.status), _field(snapshot, "fiscal_period_end", ""), statement_source, " ".join(capital_returns.notes)),
        SectionEvidence("financial_trends", "Financial health and trends", _status(_field(financial_trends, "availability_status")), _field(snapshot, "fiscal_period_end", ""), str(_field(financial_trends, "source", "") or statement_source), str(_field(financial_trends, "note", "") or "")),
        SectionEvidence("valuation", "Valuation and sensitivity", _status(valuation.status), _field(price_facts, "as_of_date", ""), "valuation-v1", " ".join(valuation.notes)),
        SectionEvidence("governance", "Governance and ownership", governance.status, governance.as_of_date, "filed PIT ownership evidence", " ".join(governance.notes)),
        SectionEvidence("thesis", "Measurable thesis and scenarios", thesis.status, _field(snapshot, "fiscal_period_end", ""), LONG_TERM_ANALYSIS_POLICY_VERSION, " ".join(thesis.notes)),
        SectionEvidence(
            "developments", "Recent developments",
            "available" if recent_developments else "unavailable",
            str(_field(recent_developments[0], "published", "") or "") if recent_developments else "",
            str(_field(recent_developments[0], "source", "") or "") if recent_developments else "",
            "Recent developments are a bounded context modifier, independent of financial-section evidence.",
        ),
        SectionEvidence(
            "score", "Score and evidence reconciliation",
            "available" if _field(output, "alpha_score") is not None else "unavailable",
            str(_field(snapshot, "as_of_date", "") or ""),
            "fundamental-rank-v3 / confidence-v2",
            "The relative score and valuation verdict remain independent.",
        ),
    ]
    return LongTermAnalysis(
        moat_proxy=moat,
        governance=governance,
        thesis=thesis,
        section_evidence=sections,
    )


__all__ = [
    "LONG_TERM_ANALYSIS_POLICY_VERSION",
    "GovernanceAnalysis",
    "LongTermAnalysis",
    "MoatProxyAnalysis",
    "MoatProxyComponent",
    "SectionEvidence",
    "ThesisAnalysis",
    "ThesisDriver",
    "ThesisScenario",
    "calculate_long_term_analysis",
]
