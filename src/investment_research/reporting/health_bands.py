"""Presentation-only absolute health and plausibility checks for report metrics.

These rules never participate in scoring.  They stop a peer-relative result
from being presented as an unconditional strength when the absolute value is
unhealthy, economically ambiguous, or outside a reviewed display range.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal


HealthStatus = Literal["healthy", "caution", "context_dependent", "implausible", "unavailable"]


@dataclass(frozen=True)
class HealthAssessment:
    status: HealthStatus
    absolute_health_note: str
    plausibility_note: str = ""

    @property
    def headline_eligible(self) -> bool:
        return self.status == "healthy"


@dataclass(frozen=True)
class _HealthRule:
    plausible_min: float
    plausible_max: float
    caution_below: float | None = None
    caution_above: float | None = None
    caution_note: str = ""
    healthy_note: str = "The absolute value is within the reviewed healthy display band."
    context_note: str = ""


_RULES: dict[str, _HealthRule] = {
    "roe": _HealthRule(-1.0, 2.0, caution_below=0.0, caution_note="A negative return on equity is an absolute caution even if it ranks well in a weak peer group."),
    "operating_margin": _HealthRule(-2.0, 1.0, caution_below=0.0, caution_note="A negative operating margin means the core business did not cover normal operating costs."),
    "fcf_conversion": _HealthRule(-5.0, 5.0, caution_below=0.0, caution_note="Negative cash conversion means reported profit was not supported by free cash flow in this period."),
    "ocf_to_ebitda": _HealthRule(-5.0, 5.0, caution_below=0.0, caution_note="Negative operating cash backing is an absolute caution."),
    "revenue_cagr_3y": _HealthRule(-1.0, 5.0, caution_below=0.0, caution_note="Sales contracted over the measured period."),
    "fcf_cagr_3y": _HealthRule(-5.0, 10.0, caution_below=0.0, caution_note="Free cash flow contracted over the measured period."),
    "revenue_acceleration": _HealthRule(-5.0, 5.0, context_note="Acceleration is contextual: a higher growth rate can still be weak, volatile, or driven by a low base."),
    "debt_to_equity": _HealthRule(0.0, 20.0, caution_above=2.0, caution_note="Debt above twice shareholder equity is an absolute leverage caution for a non-financial company."),
    "current_ratio": _HealthRule(0.0, 20.0, caution_below=1.0, caution_note="Short-term assets do not cover short-term obligations on this measure."),
    "net_debt_to_ebitda": _HealthRule(-20.0, 50.0, caution_above=4.0, caution_note="Net debt above four times EBITDA is an absolute leverage caution."),
    "price_to_fcf": _HealthRule(0.0, 500.0, context_note="A valuation multiple is not an absolute strength without cash-flow durability and like-for-like context."),
    "pe_ratio": _HealthRule(0.0, 500.0, context_note="A valuation multiple is not an absolute strength without earnings quality, growth, and like-for-like context."),
    "pb_ratio": _HealthRule(0.0, 100.0, context_note="Price to book is industry-specific and is not an absolute strength by itself."),
    "total_asset_growth": _HealthRule(-1.0, 10.0, context_note="Asset growth is not inherently healthy; expansion should improve profit and cash flow."),
    "capex_intensity": _HealthRule(0.0, 5.0, context_note="Capital spending intensity is contextual; neither a high nor a low value is automatically healthy."),
    "accruals": _HealthRule(-5.0, 5.0, caution_above=0.10, caution_note="A large positive profit-to-cash gap is an earnings-quality caution."),
    "shares_outstanding_change": _HealthRule(-1.0, 10.0, caution_above=0.05, caution_note="Share count growth above 5% indicates material dilution unless explained by a value-creating transaction."),
    "dividend_yield": _HealthRule(0.0, 1.0, context_note="Dividend yield is income, not total return, and a high yield can be unsustainable."),
    "buyback_yield": _HealthRule(-5.0, 1.0, caution_below=0.0, caution_note="A negative buyback yield means net share issuance and potential dilution."),
    "piotroski_f_score": _HealthRule(0.0, 9.0, caution_below=4.0, caution_note="Fewer than four checks passed, which is an absolute financial-health caution."),
    "altman_z": _HealthRule(-20.0, 50.0, caution_below=1.8, caution_note="The displayed Z-score is within a commonly used distress-caution range; sector-specific interpretation is still required."),
}


def assess_metric_health(key: str, value: float | None) -> HealthAssessment:
    """Return display health without changing metric eligibility or score."""

    if value is None or not math.isfinite(float(value)):
        return HealthAssessment("unavailable", "The absolute value is not available.")
    rule = _RULES.get(str(key))
    if rule is None:
        return HealthAssessment(
            "context_dependent",
            "No reviewed absolute-health band is defined; interpret this value only in context.",
        )
    number = float(value)
    if number < rule.plausible_min or number > rule.plausible_max:
        return HealthAssessment(
            "implausible",
            "The absolute health of this value is not interpreted until the source is verified.",
            (
                "Outside the reviewed display range "
                f"({rule.plausible_min:g} to {rule.plausible_max:g} in raw units); verify the source and unit."
            ),
        )
    if rule.context_note:
        return HealthAssessment("context_dependent", rule.context_note)
    if rule.caution_below is not None and number < rule.caution_below:
        return HealthAssessment("caution", rule.caution_note)
    if rule.caution_above is not None and number > rule.caution_above:
        return HealthAssessment("caution", rule.caution_note)
    return HealthAssessment("healthy", rule.healthy_note)


__all__ = ["HealthAssessment", "HealthStatus", "assess_metric_health"]
