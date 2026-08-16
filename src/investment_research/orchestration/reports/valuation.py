"""Separate, display-only reverse-DCF and valuation range policy."""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping

from investment_research.orchestration.reports.capital_returns import CapitalReturnsAnalysis


from investment_research.contracts.versions import VALUATION_POLICY_VERSION
VALUATION_SOURCE_URL = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/valquestions/dcf.htm"


@dataclass(frozen=True)
class ValuationScenario:
    name: Literal["bear", "base", "bull"]
    growth_rate: float
    discount_rate: float
    terminal_growth_rate: float
    cash_flow_multiplier: float
    equity_value: float
    fair_value_per_share: float


@dataclass(frozen=True)
class ValuationSensitivityPoint:
    discount_rate: float
    growth_rate: float
    fair_value_per_share: float


@dataclass(frozen=True)
class ValuationAnalysis:
    status: Literal["available", "unavailable", "not_applicable"]
    verdict: Literal[
        "Attractive with margin of safety",
        "Near fair value",
        "Demanding",
        "Valuation unavailable",
    ] = "Valuation unavailable"
    policy_version: str = VALUATION_POLICY_VERSION
    as_of_date: str = ""
    current_price: float | None = None
    market_cap: float | None = None
    enterprise_value: float | None = None
    shares_outstanding_proxy: float | None = None
    latest_free_cash_flow: float | None = None
    historical_fcf_growth: float | None = None
    sustainable_growth: float | None = None
    reverse_dcf_implied_growth: float | None = None
    fair_value_low: float | None = None
    fair_value_base: float | None = None
    fair_value_high: float | None = None
    required_uncertainty_discount: float | None = None
    margin_of_safety: float | None = None
    scenarios: list[ValuationScenario] = field(default_factory=list)
    sensitivity: list[ValuationSensitivityPoint] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    provenance: list[dict[str, str]] = field(default_factory=list)


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _mapping(snapshot: Any, key: str) -> dict[str, float | None]:
    derived = getattr(snapshot, "derived_metrics", None)
    if derived is None and isinstance(snapshot, Mapping):
        derived = snapshot.get("derived_metrics")
    raw = (derived or {}).get(key)
    if not isinstance(raw, Mapping):
        return {}
    return {str(period)[:10]: _number(value) for period, value in raw.items()}


def _field(payload: Any, name: str, default: Any = None) -> Any:
    if isinstance(payload, Mapping):
        return payload.get(name, default)
    return getattr(payload, name, default)


def _is_financial(snapshot: Any) -> bool:
    sector = str(_field(snapshot, "sector", "") or "").lower()
    return any(token in sector for token in ("financial", "bank", "insurance", "capital market"))


def discounted_cash_flow(
    initial_fcf: float,
    growth_rate: float,
    discount_rate: float,
    terminal_growth_rate: float,
    *,
    years: int = 5,
) -> float:
    if initial_fcf <= 0 or discount_rate <= terminal_growth_rate or years < 1:
        raise ValueError("DCF requires positive FCF and discount rate above terminal growth")
    value = 0.0
    cash_flow = initial_fcf
    for year in range(1, years + 1):
        cash_flow *= 1.0 + growth_rate
        value += cash_flow / ((1.0 + discount_rate) ** year)
    terminal = cash_flow * (1.0 + terminal_growth_rate) / (discount_rate - terminal_growth_rate)
    return value + terminal / ((1.0 + discount_rate) ** years)


def solve_implied_growth(
    target_value: float,
    initial_fcf: float,
    discount_rate: float,
    terminal_growth_rate: float,
) -> float | None:
    if target_value <= 0 or initial_fcf <= 0:
        return None
    low, high = -0.20, 0.50
    low_value = discounted_cash_flow(initial_fcf, low, discount_rate, terminal_growth_rate)
    high_value = discounted_cash_flow(initial_fcf, high, discount_rate, terminal_growth_rate)
    if target_value < low_value or target_value > high_value:
        return None
    for _ in range(100):
        middle = (low + high) / 2.0
        value = discounted_cash_flow(initial_fcf, middle, discount_rate, terminal_growth_rate)
        if value < target_value:
            low = middle
        else:
            high = middle
    return (low + high) / 2.0


def _historical_growth(values: list[float]) -> float | None:
    if len(values) < 3 or any(value <= 0 for value in values):
        return None
    periods = len(values) - 1
    return (values[-1] / values[0]) ** (1.0 / periods) - 1.0


def _unavailable(
    reason: str,
    *,
    current_price: float | None = None,
    as_of_date: str = "",
    status: Literal["unavailable", "not_applicable"] = "unavailable",
) -> ValuationAnalysis:
    return ValuationAnalysis(
        status=status,
        current_price=current_price,
        as_of_date=as_of_date,
        notes=[reason],
    )


def calculate_valuation(
    snapshot: Any,
    price_facts: Any,
    capital_returns: CapitalReturnsAnalysis,
    *,
    evidence_sufficiency: float | None,
) -> ValuationAnalysis:
    """Build reverse DCF, scenarios, sensitivity, and an independent verdict."""

    current_price = _number(_field(price_facts, "last_price"))
    as_of_date = str(_field(price_facts, "as_of_date", "") or "")
    if _is_financial(snapshot):
        return _unavailable(
            "The industrial free-cash-flow DCF method is not applied to financial-sector balance sheets.",
            current_price=current_price,
            as_of_date=as_of_date,
            status="not_applicable",
        )
    if capital_returns.status not in {"available", "partial"} or capital_returns.wacc_low is None:
        return _unavailable(
            "A usable capital-returns and discount-rate range is required before valuation.",
            current_price=current_price,
            as_of_date=as_of_date,
        )
    fcf_series = _mapping(snapshot, "annual_free_cash_flow")
    ordered = [(period, value) for period, value in sorted(fcf_series.items()) if value is not None]
    values = [float(value) for _period, value in ordered]
    if len(values) < 3 or any(value <= 0 for value in values[-3:]):
        return _unavailable(
            "At least three recent positive annual free-cash-flow observations are required.",
            current_price=current_price,
            as_of_date=as_of_date,
        )
    growth_rates = [values[index] / values[index - 1] - 1.0 for index in range(1, len(values))]
    if any(abs(rate) > 1.0 for rate in growth_rates[-4:]):
        return _unavailable(
            "Recent free cash flow is structurally unstable, so the DCF is withheld.",
            current_price=current_price,
            as_of_date=as_of_date,
        )
    latest_fcf = values[-1]
    source_freshness = _field(snapshot, "source_freshness", {}) or {}
    derived_fcf_periods = list(
        source_freshness.get("derived_annual_free_cash_flow_periods", [])
        if isinstance(source_freshness, Mapping)
        else []
    )
    historical_growth = _historical_growth(values[-6:])
    derived = _field(snapshot, "derived_metrics", {}) or {}
    market_cap = _number(derived.get("market_cap"))
    debt = next((value for _period, value in sorted(_mapping(snapshot, "annual_total_debt").items(), reverse=True) if value is not None), None)
    cash = next((value for _period, value in sorted((_mapping(snapshot, "annual_cash") or _mapping(snapshot, "annual_cash_and_equivalents")).items(), reverse=True) if value is not None), None)
    if current_price is None or current_price <= 0 or market_cap is None or market_cap <= 0:
        return _unavailable(
            "Current price and positive market capitalisation are required.",
            current_price=current_price,
            as_of_date=as_of_date,
        )
    shares = market_cap / current_price
    enterprise_value = market_cap + (debt or 0.0) - (cash or 0.0)
    wacc_low = float(capital_returns.wacc_low)
    wacc_high = float(capital_returns.wacc_high)
    base_discount = (wacc_low + wacc_high) / 2.0
    sustainable = capital_returns.implied_sustainable_growth
    growth_candidates = [value for value in (historical_growth, sustainable) if value is not None]
    base_growth = statistics.median(growth_candidates) if growth_candidates else 0.04
    base_growth = max(-0.02, min(0.12, base_growth))
    assumptions = {
        "bear": (max(-0.05, base_growth - 0.04), min(0.20, wacc_high + 0.01), 0.02, 0.85),
        "base": (base_growth, base_discount, 0.025, 1.0),
        "bull": (min(0.18, base_growth + 0.04), max(0.06, wacc_low - 0.01), 0.03, 1.15),
    }
    scenarios: list[ValuationScenario] = []
    for name in ("bear", "base", "bull"):
        growth, discount, terminal, multiplier = assumptions[name]
        equity_value = discounted_cash_flow(
            latest_fcf * multiplier,
            growth,
            discount,
            terminal,
        )
        scenarios.append(
            ValuationScenario(
                name=name,  # type: ignore[arg-type]
                growth_rate=growth,
                discount_rate=discount,
                terminal_growth_rate=terminal,
                cash_flow_multiplier=multiplier,
                equity_value=equity_value,
                fair_value_per_share=equity_value / shares,
            )
        )
    base_value = scenarios[1].fair_value_per_share
    quality = max(0.0, min(1.0, evidence_sufficiency if evidence_sufficiency is not None else 0.5))
    widening = 1.0 + (1.0 - quality) * 0.50
    low_value = max(0.0, base_value - (base_value - scenarios[0].fair_value_per_share) * widening)
    high_value = base_value + (scenarios[2].fair_value_per_share - base_value) * widening
    required_discount = 0.10 + (1.0 - quality) * 0.15
    attractive_threshold = low_value * (1.0 - required_discount)
    if current_price <= attractive_threshold:
        verdict = "Attractive with margin of safety"
    elif current_price <= high_value:
        verdict = "Near fair value"
    else:
        verdict = "Demanding"
    margin_of_safety = low_value / current_price - 1.0
    implied_growth = solve_implied_growth(
        market_cap,
        latest_fcf,
        base_discount,
        0.025,
    )
    sensitivity: list[ValuationSensitivityPoint] = []
    for discount in (max(0.06, base_discount - 0.01), base_discount, base_discount + 0.01):
        for growth in (max(-0.05, base_growth - 0.02), base_growth, min(0.20, base_growth + 0.02)):
            value = discounted_cash_flow(latest_fcf, growth, discount, 0.025) / shares
            sensitivity.append(
                ValuationSensitivityPoint(
                    discount_rate=discount,
                    growth_rate=growth,
                    fair_value_per_share=value,
                )
            )
    return ValuationAnalysis(
        status="available",
        verdict=verdict,  # type: ignore[arg-type]
        as_of_date=as_of_date,
        current_price=current_price,
        market_cap=market_cap,
        enterprise_value=enterprise_value,
        shares_outstanding_proxy=shares,
        latest_free_cash_flow=latest_fcf,
        historical_fcf_growth=historical_growth,
        sustainable_growth=sustainable,
        reverse_dcf_implied_growth=implied_growth,
        fair_value_low=low_value,
        fair_value_base=base_value,
        fair_value_high=high_value,
        required_uncertainty_discount=required_discount,
        margin_of_safety=margin_of_safety,
        scenarios=scenarios,
        sensitivity=sensitivity,
        notes=[
            (
                "Annual free cash flow includes visibly derived observations calculated as "
                "operating cash flow less absolute capital expenditure; the DCF uses that "
                "series as an equity-cash-flow proxy."
                if derived_fcf_periods
                else "The DCF uses reported free cash flow as an equity-cash-flow proxy; it is not a certified appraisal."
            ),
            "Evidence quality widens the scenario range and uncertainty discount; it does not certify accuracy.",
            "The valuation verdict is separate from the relative research score.",
        ],
        provenance=[
            {
                "name": "DCF method reference",
                "version": "valuation-v1",
                "url": VALUATION_SOURCE_URL,
            }
        ],
    )


__all__ = [
    "VALUATION_POLICY_VERSION",
    "ValuationAnalysis",
    "ValuationScenario",
    "ValuationSensitivityPoint",
    "calculate_valuation",
    "discounted_cash_flow",
    "solve_implied_growth",
]
