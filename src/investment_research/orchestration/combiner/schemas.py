"""Pydantic contracts for combined recommendations."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


RecommendationLabel = Literal["STRONG BUY", "BUY", "WATCHLIST", "HOLD", "AVOID"]
ConfidenceLabel = Literal["high", "medium", "low"]


class CombinedRecommendation(BaseModel):
    """Final recommendation after fundamentals, sentiment, and regime modifiers."""

    ticker: str
    base_label: RecommendationLabel
    final_label: RecommendationLabel
    alpha_score: float
    combined_score: float
    base_confidence: str
    adjusted_confidence: ConfidenceLabel
    sentiment_score: float | None = None
    sentiment_conviction: float | None = None
    investment_horizon: Literal["long_term", "short_term", "intraday"] = "short_term"
    regime_overall: str = "UNKNOWN"
    regime_context: dict[str, str] = Field(default_factory=dict)
    confidence_components: dict[str, str] = Field(default_factory=dict)
    ownership_context: dict = Field(default_factory=dict)
    modifiers: list[str] = Field(default_factory=list)
    risk_warnings: list[str] = Field(default_factory=list)
    explanation: str = ""
    explanation_source: Literal["deterministic", "ollama", "fallback"] = "deterministic"
    explanation_model: str | None = None
    diagnostics: list[str] = Field(default_factory=list)
