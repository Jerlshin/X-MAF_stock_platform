"""Guarded, display-only returns-on-capital and reinvestment analysis."""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping


from investment_research.contracts.versions import (
    CAPITAL_RETURNS_POLICY_VERSION,
    WACC_POLICY_VERSION,
)
INDIA_STATUTORY_TAX_FALLBACK = 0.25168
INDIA_TAX_SOURCE_URL = "https://www.incometax.gov.in/iec/foportal/help/company/return-applicable"
WACC_SOURCE_URL = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datacurrent.html"
COUNTRY_RISK_SOURCE_URL = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/ctryprem.html"


# Reviewed broad ranges informed by the January 2026 NYU Stern
# industry/country datasets. They are policy assumptions, not point estimates.
INDIA_SECTOR_WACC_RANGES: dict[str, tuple[float, float]] = {
    "Communication Services": (0.09, 0.125),
    "Consumer Discretionary": (0.09, 0.125),
    "Consumer Staples": (0.08, 0.11),
    "Energy": (0.09, 0.13),
    "Health Care": (0.085, 0.115),
    "Industrials": (0.09, 0.125),
    "Information Technology": (0.09, 0.12),
    "Materials": (0.09, 0.135),
    "Real Estate": (0.085, 0.125),
    "Utilities": (0.075, 0.105),
}
DEFAULT_WACC_RANGE = (0.08, 0.14)


@dataclass(frozen=True)
class CapitalReturnYear:
    period: str
    operating_income: float | None = None
    tax_rate: float | None = None
    tax_rate_source: str = ""
    nopat: float | None = None
    invested_capital: float | None = None
    average_invested_capital: float | None = None
    roic: float | None = None
    reinvestment_rate: float | None = None
    sustainable_growth: float | None = None
    status: str = "unavailable"


@dataclass(frozen=True)
class CapitalAllocationSummary:
    period_start: str = ""
    period_end: str = ""
    capex: float | None = None
    acquisitions: float | None = None
    dividends: float | None = None
    buybacks: float | None = None
    issuance: float | None = None
    debt_reduction: float | None = None
    coverage: dict[str, int] = field(default_factory=dict)
    note: str = ""


@dataclass(frozen=True)
class CapitalReturnsAnalysis:
    status: Literal["available", "partial", "insufficient", "not_applicable"]
    policy_version: str = CAPITAL_RETURNS_POLICY_VERSION
    wacc_policy_version: str = WACC_POLICY_VERSION
    rows: list[CapitalReturnYear] = field(default_factory=list)
    roic_average: float | None = None
    roic_median: float | None = None
    roic_minimum: float | None = None
    roic_maximum: float | None = None
    roic_standard_deviation: float | None = None
    roic_years: int = 0
    stability_label: str = "Unavailable"
    wacc_low: float | None = None
    wacc_high: float | None = None
    roic_wacc_spread_low: float | None = None
    roic_wacc_spread_high: float | None = None
    reinvestment_rate: float | None = None
    implied_sustainable_growth: float | None = None
    tax_fallback_used: bool = False
    capital_allocation: CapitalAllocationSummary = field(default_factory=CapitalAllocationSummary)
    provenance: list[dict[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _mapping(payload: Any, key: str) -> dict[str, float | None]:
    derived = getattr(payload, "derived_metrics", None)
    if derived is None and isinstance(payload, Mapping):
        derived = payload.get("derived_metrics")
    raw = (derived or {}).get(key)
    if not isinstance(raw, Mapping):
        return {}
    return {str(period)[:10]: _number(value) for period, value in raw.items()}


def _text_field(snapshot: Any, name: str) -> str:
    value = snapshot.get(name) if isinstance(snapshot, Mapping) else getattr(snapshot, name, "")
    return str(value or "")


def _is_financial_sector(sector: str) -> bool:
    normalized = sector.lower()
    return any(token in normalized for token in ("financial", "bank", "insurance", "capital market"))


def _tax_rate(
    pretax_income: float | None,
    tax_provision: float | None,
    *,
    market: str,
) -> tuple[float | None, str, bool]:
    if pretax_income is not None and pretax_income > 0 and tax_provision is not None:
        effective = tax_provision / pretax_income
        if 0.0 <= effective <= 0.60:
            return effective, "reported effective tax rate", False
    if market in {"IN", "INDIA", "NSE", "BSE"}:
        return (
            INDIA_STATUTORY_TAX_FALLBACK,
            "statutory fallback assumption: India section 115BAA (22% plus surcharge and cess)",
            True,
        )
    return None, "tax rate unavailable", False


def _sum_abs(values: dict[str, float | None], periods: list[str]) -> float | None:
    usable = [abs(value) for period in periods if (value := values.get(period)) is not None]
    return sum(usable) if usable else None


def _capital_allocation(snapshot: Any, periods: list[str]) -> CapitalAllocationSummary:
    selected = periods[-5:]
    if not selected:
        return CapitalAllocationSummary(note="No annual capital-allocation series were available.")
    keys = {
        "capex": "annual_capex",
        "acquisitions": "annual_acquisitions",
        "dividends": "annual_dividends_paid",
        "buybacks": "annual_stock_repurchases",
        "issuance": "annual_stock_issuance",
    }
    series = {name: _mapping(snapshot, key) for name, key in keys.items()}
    debt = _mapping(snapshot, "annual_total_debt")
    debt_values = [(period, debt.get(period)) for period in selected if debt.get(period) is not None]
    debt_reduction = None
    if len(debt_values) >= 2:
        debt_reduction = max(0.0, float(debt_values[0][1]) - float(debt_values[-1][1]))
    return CapitalAllocationSummary(
        period_start=selected[0],
        period_end=selected[-1],
        capex=_sum_abs(series["capex"], selected),
        acquisitions=_sum_abs(series["acquisitions"], selected),
        dividends=_sum_abs(series["dividends"], selected),
        buybacks=_sum_abs(series["buybacks"], selected),
        issuance=_sum_abs(series["issuance"], selected),
        debt_reduction=debt_reduction,
        coverage={
            name: sum(series[name].get(period) is not None for period in selected)
            for name in keys
        },
        note="Amounts are five-year absolute cash-flow totals; missing categories remain unavailable.",
    )


def calculate_capital_returns(snapshot: Any) -> CapitalReturnsAnalysis:
    """Calculate NOPAT, average invested capital, ROIC, and reinvestment."""

    sector = _text_field(snapshot, "sector")
    if _is_financial_sector(sector):
        return CapitalReturnsAnalysis(
            status="not_applicable",
            notes=[
                "Industrial-company invested-capital ROIC is not applied to financial-sector balance sheets."
            ],
        )

    operating = _mapping(snapshot, "annual_operating_income")
    pretax = _mapping(snapshot, "annual_pretax_income")
    tax = _mapping(snapshot, "annual_tax_provision")
    debt = _mapping(snapshot, "annual_total_debt")
    equity = _mapping(snapshot, "annual_equity")
    cash = _mapping(snapshot, "annual_cash") or _mapping(snapshot, "annual_cash_and_equivalents")
    periods = sorted({*operating, *pretax, *tax, *debt, *equity, *cash})[-10:]
    if not periods:
        return CapitalReturnsAnalysis(
            status="insufficient",
            notes=["No annual operating-income and invested-capital series were available."],
        )

    market = _text_field(snapshot, "market").upper()
    rows: list[CapitalReturnYear] = []
    previous_invested: float | None = None
    fallback_used = False
    roic_values: list[float] = []
    reinvestment_values: list[float] = []
    for period in periods:
        operating_income = operating.get(period)
        rate, rate_source, used_fallback = _tax_rate(
            pretax.get(period), tax.get(period), market=market
        )
        fallback_used = fallback_used or used_fallback
        nopat = (
            operating_income * (1.0 - rate)
            if operating_income is not None and rate is not None
            else None
        )
        components = (debt.get(period), equity.get(period), cash.get(period))
        invested = (
            components[0] + components[1] - components[2]
            if all(value is not None for value in components)
            else None
        )
        average_invested = (
            (previous_invested + invested) / 2.0
            if previous_invested is not None and invested is not None
            else None
        )
        if invested is not None and invested <= 0:
            status = "non_positive_invested_capital"
            average_invested = None
        elif average_invested is not None and average_invested <= 0:
            status = "non_positive_average_invested_capital"
            average_invested = None
        elif nopat is None or average_invested is None:
            status = "incomplete"
        else:
            status = "available"
        roic = nopat / average_invested if status == "available" else None
        reinvestment = (
            (invested - previous_invested) / nopat
            if invested is not None
            and previous_invested is not None
            and nopat not in (None, 0)
            else None
        )
        sustainable = roic * reinvestment if roic is not None and reinvestment is not None else None
        if roic is not None and math.isfinite(roic):
            roic_values.append(roic)
        if reinvestment is not None and math.isfinite(reinvestment) and 0.0 <= reinvestment <= 1.5:
            reinvestment_values.append(reinvestment)
        rows.append(
            CapitalReturnYear(
                period=period,
                operating_income=operating_income,
                tax_rate=rate,
                tax_rate_source=rate_source,
                nopat=nopat,
                invested_capital=invested,
                average_invested_capital=average_invested,
                roic=roic,
                reinvestment_rate=reinvestment,
                sustainable_growth=sustainable,
                status=status,
            )
        )
        previous_invested = invested if invested is not None and invested > 0 else None

    wacc_low, wacc_high = INDIA_SECTOR_WACC_RANGES.get(sector, DEFAULT_WACC_RANGE)
    roic_average = statistics.fmean(roic_values) if roic_values else None
    roic_stdev = statistics.pstdev(roic_values) if len(roic_values) >= 2 else None
    reinvestment_rate = statistics.median(reinvestment_values) if reinvestment_values else None
    sustainable_growth = (
        roic_average * reinvestment_rate
        if roic_average is not None and reinvestment_rate is not None
        else None
    )
    if roic_stdev is None or roic_average in (None, 0):
        stability = "Unavailable"
    elif roic_stdev / abs(roic_average) <= 0.25:
        stability = "Stable"
    elif roic_stdev / abs(roic_average) <= 0.50:
        stability = "Variable"
    else:
        stability = "Unstable"
    status_value: Literal["available", "partial", "insufficient", "not_applicable"]
    status_value = "available" if len(roic_values) >= 5 else "partial" if roic_values else "insufficient"
    notes = [
        "Reported cash is used as a conservative excess-cash proxy; no operating-cash reserve is inferred.",
        "The WACC range is a versioned sector assumption and does not create an investment verdict.",
    ]
    if fallback_used:
        notes.append("At least one year uses the visible India statutory-tax fallback assumption.")
    return CapitalReturnsAnalysis(
        status=status_value,
        rows=rows,
        roic_average=roic_average,
        roic_median=statistics.median(roic_values) if roic_values else None,
        roic_minimum=min(roic_values) if roic_values else None,
        roic_maximum=max(roic_values) if roic_values else None,
        roic_standard_deviation=roic_stdev,
        roic_years=len(roic_values),
        stability_label=stability,
        wacc_low=wacc_low,
        wacc_high=wacc_high,
        roic_wacc_spread_low=(roic_average - wacc_high if roic_average is not None else None),
        roic_wacc_spread_high=(roic_average - wacc_low if roic_average is not None else None),
        reinvestment_rate=reinvestment_rate,
        implied_sustainable_growth=sustainable_growth,
        tax_fallback_used=fallback_used,
        capital_allocation=_capital_allocation(snapshot, periods),
        provenance=[
            {"name": "India tax fallback", "version": "AY-2026-27", "url": INDIA_TAX_SOURCE_URL},
            {"name": "Sector cost-of-capital assumptions", "version": "January 2026", "url": WACC_SOURCE_URL},
            {"name": "India country-risk assumptions", "version": "January 2026", "url": COUNTRY_RISK_SOURCE_URL},
        ],
        notes=notes,
    )


__all__ = [
    "CAPITAL_RETURNS_POLICY_VERSION",
    "CapitalAllocationSummary",
    "CapitalReturnYear",
    "CapitalReturnsAnalysis",
    "INDIA_SECTOR_WACC_RANGES",
    "INDIA_STATUTORY_TAX_FALLBACK",
    "WACC_POLICY_VERSION",
    "calculate_capital_returns",
]
