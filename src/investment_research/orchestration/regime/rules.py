"""Deterministic market regime classification rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import pandas as pd

from investment_research.orchestration.regime.schemas import RegimeFeatures


EquityTrendRegime = Literal["BULL", "BEAR", "SIDEWAYS", "UNKNOWN"]
VolatilityRegime = Literal["LOW_VOL", "NORMAL_VOL", "HIGH_VOL", "UNKNOWN"]
RateRegime = Literal["EASING", "NEUTRAL", "TIGHTENING", "UNKNOWN"]
MacroGrowthRegime = Literal["EXPANSION", "SLOWDOWN", "CONTRACTION", "RECOVERY", "UNKNOWN"]
OverallRegime = Literal["RISK_ON", "RISK_OFF", "MIXED", "UNKNOWN"]


@dataclass(frozen=True)
class RuleResult:
    regime: str
    drivers: list[str] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)


def _is_missing(value: float | None) -> bool:
    return value is None or bool(pd.isna(value))


def classify_equity_trend(features: RegimeFeatures) -> RuleResult:
    """Classify equity trend from 6-month return, drawdown, and optional ADX."""

    ret_6m = features.index_return_6m
    drawdown = features.drawdown_6m
    if _is_missing(ret_6m) or _is_missing(drawdown):
        return RuleResult(
            "UNKNOWN",
            diagnostics=["equity_trend: missing index_return_6m or drawdown_6m"],
        )

    assert ret_6m is not None
    assert drawdown is not None
    if ret_6m > 0.08 and drawdown > -0.10:
        return RuleResult(
            "BULL",
            drivers=[f"index_return_6m={ret_6m:.2%} > 8% and drawdown_6m={drawdown:.2%} > -10%"],
        )
    if ret_6m < -0.08 or drawdown < -0.20:
        return RuleResult(
            "BEAR",
            drivers=[f"index_return_6m={ret_6m:.2%} < -8% or drawdown_6m={drawdown:.2%} < -20%"],
        )

    drivers = [f"index_return_6m={ret_6m:.2%} and drawdown_6m={drawdown:.2%} imply range-bound trend"]
    if not _is_missing(features.adx_14) and features.adx_14 is not None and features.adx_14 < 20.0:
        drivers.append(f"adx_14={features.adx_14:.2f} < 20 confirms weak trend")
    return RuleResult("SIDEWAYS", drivers=drivers)


def classify_volatility(features: RegimeFeatures) -> RuleResult:
    """Classify volatility from latest VIX and low/high thresholds."""

    vix_level = features.vix_level
    if _is_missing(vix_level):
        return RuleResult("UNKNOWN", diagnostics=["volatility: missing vix_level"])

    assert vix_level is not None
    low = 15.0 if _is_missing(features.vix_low_threshold) else float(features.vix_low_threshold)
    high = 25.0 if _is_missing(features.vix_high_threshold) else float(features.vix_high_threshold)

    if vix_level >= high:
        return RuleResult("HIGH_VOL", drivers=[f"vix_level={vix_level:.2f} >= high_threshold={high:.2f}"])
    if vix_level <= low:
        return RuleResult("LOW_VOL", drivers=[f"vix_level={vix_level:.2f} <= low_threshold={low:.2f}"])
    return RuleResult(
        "NORMAL_VOL",
        drivers=[f"vix_level={vix_level:.2f} between thresholds {low:.2f}-{high:.2f}"],
    )


def classify_rates(features: RegimeFeatures) -> RuleResult:
    """Classify rates from the 6-month change in percentage points."""

    rate_change = features.rate_change_6m
    if _is_missing(rate_change):
        return RuleResult("UNKNOWN", diagnostics=["rates: missing rate_change_6m"])

    assert rate_change is not None
    if rate_change > 0.50:
        return RuleResult("TIGHTENING", drivers=[f"rate_change_6m={rate_change:.2f} > 0.50"])
    if rate_change < -0.50:
        return RuleResult("EASING", drivers=[f"rate_change_6m={rate_change:.2f} < -0.50"])
    return RuleResult("NEUTRAL", drivers=[f"rate_change_6m={rate_change:.2f} between -0.50 and 0.50"])


def classify_macro_growth(features: RegimeFeatures) -> RuleResult:
    """Classify macro growth from yield-curve slope and 6-month rate change."""

    slope = features.yield_curve_slope
    rate_change = features.rate_change_6m
    if _is_missing(slope):
        return RuleResult("UNKNOWN", diagnostics=["macro_growth: missing yield_curve_slope"])

    assert slope is not None
    if slope < -0.10:
        drivers = [f"yield_curve_slope={slope:.2f} < -0.10: inverted curve, elevated recession risk"]
        if not _is_missing(rate_change) and rate_change is not None:
            if rate_change > 0.25:
                drivers.append(f"rate_change_6m={rate_change:.2f} > 0.25: tightening reinforces contraction risk")
            elif rate_change < -0.25:
                drivers.append(f"rate_change_6m={rate_change:.2f} < -0.25: easing offsets but does not remove inversion risk")
        return RuleResult("CONTRACTION", drivers=drivers)

    if _is_missing(rate_change):
        return RuleResult("UNKNOWN", diagnostics=["macro_growth: missing rate_change_6m"])

    assert rate_change is not None
    if slope > 0.0:
        if rate_change < -0.25:
            return RuleResult(
                "RECOVERY",
                drivers=[f"yield_curve_slope={slope:.2f} > 0 and rate_change_6m={rate_change:.2f} < -0.25"],
            )
        if rate_change > 0.25:
            return RuleResult(
                "SLOWDOWN",
                drivers=[f"yield_curve_slope={slope:.2f} > 0 but rate_change_6m={rate_change:.2f} > 0.25"],
            )
        return RuleResult(
            "EXPANSION",
            drivers=[f"yield_curve_slope={slope:.2f} > 0 and rate_change_6m={rate_change:.2f} between -0.25 and 0.25"],
        )

    if rate_change < -0.25:
        return RuleResult(
            "RECOVERY",
            drivers=[f"yield_curve_slope={slope:.2f} near flat and rate_change_6m={rate_change:.2f} < -0.25"],
        )
    return RuleResult(
        "SLOWDOWN",
        drivers=[f"yield_curve_slope={slope:.2f} between -0.10 and 0.00"],
    )


def classify_overall(equity: EquityTrendRegime, volatility: VolatilityRegime) -> RuleResult:
    """Combine equity trend and volatility into the top-level regime."""

    if equity == "UNKNOWN" and volatility == "UNKNOWN":
        return RuleResult("UNKNOWN", diagnostics=["overall: equity trend and volatility are both unknown"])
    if equity == "BULL" and volatility != "HIGH_VOL":
        return RuleResult("RISK_ON", drivers=[f"overall: equity={equity}, volatility={volatility}"])
    if equity == "BEAR" or volatility == "HIGH_VOL":
        return RuleResult("RISK_OFF", drivers=[f"overall: equity={equity}, volatility={volatility}"])
    return RuleResult("MIXED", drivers=[f"overall: equity={equity}, volatility={volatility}"])
