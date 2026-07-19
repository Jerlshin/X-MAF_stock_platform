"""Pydantic contracts for orchestrator-level market regime context."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class RegimeFeatures(BaseModel):
    """Numerical market features consumed by the rule-based regime classifier."""

    index_return_3m: float | None = None
    index_return_6m: float | None = None
    drawdown_6m: float | None = None
    index_volatility_3m: float | None = None
    vix_level: float | None = None
    vix_low_threshold: float | None = None
    vix_high_threshold: float | None = None
    adx_14: float | None = None
    rate_change_6m: float | None = None
    yield_curve_slope: float | None = None
    sector_breadth: float | None = None


class RegimeNodeOutput(BaseModel):
    """Structured market regime output emitted by the orchestrator regime node."""

    equity_trend_regime: Literal["BULL", "BEAR", "SIDEWAYS", "UNKNOWN"]
    volatility_regime: Literal["LOW_VOL", "NORMAL_VOL", "HIGH_VOL", "UNKNOWN"]
    rate_regime: Literal["EASING", "NEUTRAL", "TIGHTENING", "UNKNOWN"]
    macro_growth_regime: Literal["EXPANSION", "SLOWDOWN", "CONTRACTION", "RECOVERY", "UNKNOWN"]
    overall_regime: Literal["RISK_ON", "RISK_OFF", "MIXED", "UNKNOWN"]
    confidence: float
    drivers: list[str] = Field(default_factory=list)
    features_used: dict[str, float | None] = Field(default_factory=dict)
    diagnostics: list[str] = Field(default_factory=list)
