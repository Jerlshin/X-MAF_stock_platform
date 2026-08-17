"""Plain-language terminology and formatting for report presentation.

This module is intentionally presentation-only. Scoring code keeps its stable
internal keys while retail surfaces resolve those keys through this registry.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Literal

from investment_research.contracts.factor_definitions import (
    FINANCIAL_SECTOR_TOKENS as _FINANCIAL_SECTOR_TOKENS,
)
from investment_research.contracts.metric_names import METRIC_DISPLAY_NAMES


MetricFormat = Literal[
    "number",
    "percent",
    "percentage_points",
    "score",
    "piotroski",
    "money",
]


@dataclass(frozen=True)
class TermDefinition:
    key: str
    plain_name: str
    technical_name: str
    meaning: str
    interpretation: str
    caveat: str
    format_kind: MetricFormat = "number"
    higher_is_better: bool | None = None
    excluded_sector_tokens: tuple[str, ...] = ()
    definition_version: str = "retail-terms-v1"
    review_status: str = "pending_finance_review"

    def applies_to(self, sector: str | None) -> bool:
        normalized = str(sector or "").strip().lower()
        return not any(token in normalized for token in self.excluded_sector_tokens)


# Which sectors are "financial" is one fact, and it decides two things that
# must agree: `contracts/factor_definitions.py` withholds the industrial DCF
# and Altman-Z formulas for those sectors, and this registry suppresses the
# matching retail explanations. A second copy lived here until the 2026-08-17
# audit. The two memberships were spelled differently but matched identically,
# because both test by substring — `"bank"` already covers `"banks"` and
# `"banking"` — so this is a de-duplication, not a behaviour change. Sorted
# into a tuple because `TermDefinition.excluded_sector_tokens` is a tuple and
# the ordering must not depend on set iteration.
FINANCIAL_SECTOR_TOKENS: tuple[str, ...] = tuple(sorted(_FINANCIAL_SECTOR_TOKENS))


TERMS: dict[str, TermDefinition] = {
    "roe": TermDefinition(
        key="roe",
        plain_name="Profit on shareholders' money",
        technical_name="Return on equity",
        meaning="Annual profit for every 100 rupees of shareholder money in the business.",
        interpretation="Compare it with companies in the same industry.",
        caveat="Borrowing can make this number look stronger, so it should not be read alone.",
        format_kind="percent",
        higher_is_better=True,
    ),
    "operating_margin": TermDefinition(
        key="operating_margin",
        plain_name="Profit left from each sale",
        technical_name="Operating margin",
        meaning="The share of sales left after the normal costs of running the business.",
        interpretation="A larger margin is usually better when compared with similar companies.",
        caveat="Normal margins differ widely by industry.",
        format_kind="percent",
        higher_is_better=True,
    ),
    "fcf_conversion": TermDefinition(
        key="fcf_conversion",
        plain_name="How much profit became cash",
        technical_name="Free-cash-flow conversion",
        meaning="How much reported profit arrived as cash the company could use.",
        interpretation="A value near 1 means most reported profit became cash.",
        caveat="One unusual investment year can temporarily reduce this measure.",
        higher_is_better=True,
    ),
    "ocf_to_ebitda": TermDefinition(
        key="ocf_to_ebitda",
        plain_name="Cash backing for operating profit",
        technical_name="Operating cash flow to EBITDA",
        meaning="How much operating profit was supported by cash collected by the business.",
        interpretation="Higher values generally mean stronger cash backing.",
        caveat="Working-capital timing can move this sharply between periods.",
        higher_is_better=True,
    ),
    "revenue_cagr_3y": TermDefinition(
        key="revenue_cagr_3y",
        plain_name="Average annual sales growth",
        technical_name="Three-year revenue CAGR",
        meaning="The average yearly change in sales over the last three years.",
        interpretation="Positive means sales grew; compare the pace with similar companies.",
        caveat="Past sales growth does not guarantee future growth.",
        format_kind="percent",
        higher_is_better=True,
    ),
    "fcf_cagr_3y": TermDefinition(
        key="fcf_cagr_3y",
        plain_name="Average annual cash growth",
        technical_name="Three-year free-cash-flow CAGR",
        meaning="The average yearly change in cash left after business investment.",
        interpretation="Positive and steady growth is generally supportive.",
        caveat="Free cash flow can be uneven for companies making large investments.",
        format_kind="percent",
        higher_is_better=True,
    ),
    "revenue_acceleration": TermDefinition(
        key="revenue_acceleration",
        plain_name="Whether sales growth is speeding up",
        technical_name="Revenue acceleration",
        meaning="The change in the sales-growth rate compared with the previous year.",
        interpretation="Positive means growth sped up; negative means it slowed.",
        caveat="A single unusual year can distort the comparison.",
        format_kind="percentage_points",
        higher_is_better=True,
    ),
    "debt_to_equity": TermDefinition(
        key="debt_to_equity",
        plain_name="Borrowing compared with owners' money",
        technical_name="Debt to equity",
        meaning="Debt for every 1 rupee of shareholder money.",
        interpretation="Lower borrowing is usually safer among comparable non-financial companies.",
        caveat="This measure is not comparable across every industry and is less useful for banks.",
        higher_is_better=False,
    ),
    "current_ratio": TermDefinition(
        key="current_ratio",
        plain_name="Ability to cover near-term bills",
        technical_name="Current ratio",
        meaning="Short-term assets divided by bills due within one year.",
        interpretation="Compare it with similar companies and the company's own history.",
        caveat="It is less informative for banks and some service businesses.",
        higher_is_better=True,
    ),
    "net_debt_to_ebitda": TermDefinition(
        key="net_debt_to_ebitda",
        plain_name="Debt load compared with operating profit",
        technical_name="Net debt to EBITDA",
        meaning="Years of current operating profit represented by debt after available cash.",
        interpretation="Lower values generally indicate a lighter debt burden.",
        caveat="It is unreliable when operating profit is very small or negative.",
        higher_is_better=False,
    ),
    "price_to_fcf": TermDefinition(
        key="price_to_fcf",
        plain_name="Price paid for each rupee of free cash",
        technical_name="Price to free cash flow",
        meaning="What investors pay for each rupee of annual cash left after investment.",
        interpretation="Use it only against similar companies and the company's own history.",
        caveat="It is not meaningful when free cash flow is negative.",
        higher_is_better=False,
    ),
    "pe_ratio": TermDefinition(
        key="pe_ratio",
        plain_name="Price paid for each rupee of profit",
        technical_name="Price to earnings",
        meaning="What investors pay for each rupee of annual profit.",
        interpretation="A lower value can be cheaper, but only in a like-for-like comparison.",
        caveat="A low value may also reflect weak growth or higher risk.",
        higher_is_better=False,
    ),
    "pb_ratio": TermDefinition(
        key="pb_ratio",
        plain_name="Price paid for each rupee of net assets",
        technical_name="Price to book",
        meaning="What investors pay for assets left after subtracting liabilities.",
        interpretation="Compare it mainly within the same industry.",
        caveat="It can be less useful for businesses built on brands, software, or other intangible assets.",
        higher_is_better=False,
    ),
    "total_asset_growth": TermDefinition(
        key="total_asset_growth",
        plain_name="Growth in the company's asset base",
        technical_name="Total asset growth",
        meaning="The yearly change in everything the company owns or controls.",
        interpretation="Rapid growth needs to be supported by improving profit and cash flow.",
        caveat="Higher is not automatically better because expansion can destroy value.",
        format_kind="percent",
        higher_is_better=False,
    ),
    "capex_intensity": TermDefinition(
        key="capex_intensity",
        plain_name="Share of sales reinvested",
        technical_name="Capital-expenditure intensity",
        meaning="The share of sales spent on equipment, plants, infrastructure, or expansion.",
        interpretation="Read it with the company's growth plan and industry.",
        caveat="Neither a high nor low value is automatically good.",
        format_kind="percent",
        higher_is_better=False,
    ),
    "accruals": TermDefinition(
        key="accruals",
        plain_name="Gap between profit and cash",
        technical_name="Accruals to average assets",
        meaning="The difference between reported profit and operating cash, scaled by assets.",
        interpretation="Smaller values generally mean reported profit has stronger cash support.",
        caveat="Working-capital movements can create temporary differences.",
        format_kind="percent",
        higher_is_better=False,
    ),
    "shares_outstanding_change": TermDefinition(
        key="shares_outstanding_change",
        plain_name="Change in the number of shares",
        technical_name="Shares outstanding change",
        meaning="The yearly change in shares owned by investors.",
        interpretation="A rise can dilute each existing shareholder's ownership.",
        caveat="Employee compensation and acquisitions can explain an increase.",
        format_kind="percent",
        higher_is_better=False,
    ),
    "dividend_yield": TermDefinition(
        key="dividend_yield",
        plain_name="Cash dividend compared with share price",
        technical_name="Dividend yield",
        meaning="Annual cash dividends as a share of the company's market value.",
        interpretation="It shows current income, not total return.",
        caveat="A high yield can reflect a falling share price or an unsustainable dividend.",
        format_kind="percent",
        higher_is_better=True,
    ),
    "buyback_yield": TermDefinition(
        key="buyback_yield",
        plain_name="Net shares bought back",
        technical_name="Net buyback yield",
        meaning="Share repurchases minus new share issuance, compared with company value.",
        interpretation="Positive means the company reduced the share count on a net basis.",
        caveat="A buyback creates value only when the price paid is sensible.",
        format_kind="percent",
        higher_is_better=True,
    ),
    "piotroski_f_score": TermDefinition(
        key="piotroski_f_score",
        plain_name="Financial-health checklist",
        technical_name="Piotroski F-score",
        meaning="Nine yes-or-no checks covering profit, debt, cash and efficiency.",
        interpretation="Show it as checks passed out of nine.",
        caveat="The standard score is suppressed for financial-sector balance sheets.",
        format_kind="piotroski",
        higher_is_better=True,
        excluded_sector_tokens=FINANCIAL_SECTOR_TOKENS,
    ),
    "altman_z": TermDefinition(
        key="altman_z",
        plain_name="Financial-distress warning",
        technical_name="Altman Z-score",
        meaning="A combined balance-sheet measure used to flag possible financial distress.",
        interpretation="Use the version and cut-offs appropriate to the company's industry.",
        caveat="The standard formula is suppressed for financial-sector balance sheets.",
        higher_is_better=True,
        excluded_sector_tokens=FINANCIAL_SECTOR_TOKENS,
    ),
}


_DISPLAY_TO_KEY = {
    re.sub(r"[^a-z0-9]+", "", display.lower()): key
    for key, display in METRIC_DISPLAY_NAMES.items()
}
_DISPLAY_TO_KEY.update(
    {
        re.sub(r"[^a-z0-9]+", "", term.technical_name.lower()): key
        for key, term in TERMS.items()
    }
)
_DISPLAY_TO_KEY.update(
    {
        "returnonequity": "roe",
        "operatingmargin": "operating_margin",
        "fcfconversion": "fcf_conversion",
        "revenucagr3y": "revenue_cagr_3y",
        "debtequity": "debt_to_equity",
        "pricetofreecashflow": "price_to_fcf",
        "pricefcf": "price_to_fcf",
        "priceearnings": "pe_ratio",
        "pe": "pe_ratio",
        "pricebook": "pb_ratio",
        "pb": "pb_ratio",
        "accrualsaverageassets": "accruals",
        "capitalexpenditurerevenue": "capex_intensity",
        "netbuybackyield": "buyback_yield",
    }
)


def metric_key(value: str) -> str | None:
    if value in TERMS:
        return value
    normalized = re.sub(r"[^a-z0-9]+", "", str(value or "").lower())
    return _DISPLAY_TO_KEY.get(normalized)


def term_for(value: str) -> TermDefinition | None:
    key = metric_key(value)
    return TERMS.get(key or "")


def _finite_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _clean_negative_zero(value: float, digits: int) -> float:
    threshold = 0.5 * (10 ** -digits)
    return 0.0 if abs(value) < threshold else value


def format_metric_value(term: TermDefinition, value: Any) -> str:
    number = _finite_number(value)
    if number is None:
        return "Not available"
    if term.key == "buyback_yield" and abs(number) < 0.00005:
        return "No meaningful net buyback"
    if term.format_kind == "percent":
        percent = _clean_negative_zero(number * 100.0, 1)
        return f"{percent:.1f}%"
    if term.format_kind == "percentage_points":
        percentage_points = _clean_negative_zero(number * 100.0, 1)
        return f"{percentage_points:+.1f} pp"
    if term.format_kind == "piotroski":
        return f"{int(round(number))} of 9 checks"
    if term.format_kind == "score":
        return f"{_clean_negative_zero(number, 1):.1f} out of 100"
    return f"{_clean_negative_zero(number, 2):.2f}"


def validate_registry() -> list[str]:
    errors: list[str] = []
    required = (
        "plain_name",
        "technical_name",
        "meaning",
        "interpretation",
        "caveat",
        "definition_version",
        "review_status",
    )
    for key, term in sorted(TERMS.items()):
        if key != term.key:
            errors.append(f"{key}: registry key does not match term key {term.key}")
        for field_name in required:
            if not str(getattr(term, field_name, "") or "").strip():
                errors.append(f"{key}: missing {field_name}")
    for key in METRIC_DISPLAY_NAMES:
        if key not in TERMS:
            errors.append(f"{key}: scoring metric has no terminology entry")
    return errors


CONTRIBUTION_LABELS = {
    "fundamental_base": "Starting business score",
    "sentiment_adjustment": "Recent-news adjustment",
    "regime_adjustment": "Market-backdrop adjustment",
    "ownership_adjustment": "Ownership-risk adjustment",
    "score_cap": "Score range adjustment",
}


SYSTEM_VIEW_LABELS = {
    "STRONG BUY": "Highest score band",
    "BUY": "Upper-middle score band",
    "WATCHLIST": "Middle score band",
    "HOLD": "Lower-middle score band",
    "AVOID": "Lowest score band",
}


CONFIDENCE_LABELS = {
    "very low": "Evidence: Insufficient",
    "low": "Evidence: Thin",
    "moderate": "Evidence: Adequate",
    "high": "Evidence: Strong",
    "very high": "Evidence: Strong",
}


REGIME_LABELS = {
    "RISK_ON": "Supportive market",
    "RISK_OFF": "Cautious market",
    "MIXED": "Mixed market",
    "UNKNOWN": "Market picture incomplete",
    "BULL": "Rising market",
    "BEAR": "Falling market",
    "SIDEWAYS": "Sideways market",
    "HIGH_VOL": "Wider price swings",
    "NORMAL_VOL": "Usual price swings",
    "LOW_VOL": "Calmer price swings",
    "TIGHTENING": "Interest rates rising",
    "EASING": "Interest rates easing",
    "NEUTRAL": "Interest rates steady",
    "EXPANSION": "Economic growth",
    "RECOVERY": "Economic recovery",
    "SLOWDOWN": "Economic slowdown",
    "CONTRACTION": "Economic contraction",
}
