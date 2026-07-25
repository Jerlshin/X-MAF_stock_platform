"""Pydantic contracts for combined recommendations."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


RecommendationLabel = Literal["STRONG BUY", "BUY", "WATCHLIST", "HOLD", "AVOID"]
ConfidenceLabel = Literal["high", "medium", "low"]
AnalysisConfidenceLabel = Literal["very low", "low", "moderate", "high", "very high"]


class ScoreContribution(BaseModel):
    """One exactly reconcilable contribution to the bounded combined score."""

    model_config = ConfigDict(extra="forbid")

    key: str
    category: Literal["base", "sentiment", "regime", "ownership", "cap"]
    points: float
    reason: str
    source: str = "deterministic_rule"


class ConfidenceComponent(BaseModel):
    """One evidence-sufficiency input and its weighted contribution."""

    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    weight: float = Field(ge=0.0, le=1.0)
    score: float = Field(ge=0.0, le=1.0)
    contribution: float
    status: str
    reason: str
    kind: Literal["weighted", "bonus", "cap"] = "weighted"


class ConfidenceAssessment(BaseModel):
    """Evidence sufficiency and signal agreement; not predictive reliability."""

    model_config = ConfigDict(extra="forbid")

    policy_version: str
    evidence_sufficiency: float = Field(ge=0.0, le=1.0)
    signal_agreement: float = Field(ge=0.0, le=1.0)
    label: AnalysisConfidenceLabel
    n_signals: int = Field(ge=0)
    components: list[ConfidenceComponent] = Field(default_factory=list)
    standardized_signals: dict[str, float] = Field(default_factory=dict)
    limiting_factors: list[str] = Field(default_factory=list)
    calibrated_hit_rate: float | None = None
    calibration_basis: str | None = None


class RecommendationRunDiff(BaseModel):
    """Structured comparison with the preceding distinct evidence observation."""

    model_config = ConfigDict(extra="forbid")

    previous_evidence_digest: str | None = None
    current_evidence_digest: str
    score_delta: float | None = None
    raw_label_changed: bool = False
    published_label_changed: bool = False
    contribution_deltas: dict[str, float] = Field(default_factory=dict)
    changed_inputs: list[str] = Field(default_factory=list)


class CombinedRecommendation(BaseModel):
    """Final recommendation after fundamentals, sentiment, and regime modifiers."""

    ticker: str
    base_label: RecommendationLabel
    final_label: RecommendationLabel
    alpha_score: float
    raw_score: float
    combined_score: float
    raw_label: RecommendationLabel
    published_label: RecommendationLabel
    base_confidence: str
    adjusted_confidence: ConfidenceLabel
    confidence_assessment: ConfidenceAssessment
    sentiment_score: float | None = None
    sentiment_conviction: float | None = None
    investment_horizon: Literal["long_term", "short_term", "intraday"] = "short_term"
    regime_overall: str = "UNKNOWN"
    regime_context: dict[str, str] = Field(default_factory=dict)
    confidence_components: dict[str, str] = Field(default_factory=dict)
    score_contributions: list[ScoreContribution] = Field(default_factory=list)
    boundary_distances: dict[str, Any] = Field(default_factory=dict)
    near_boundary: bool = False
    label_policy_reason: str = "raw label published"
    evidence_digest: str = ""
    run_diff: RecommendationRunDiff | None = None
    ownership_context: dict = Field(default_factory=dict)
    modifiers: list[str] = Field(default_factory=list)
    risk_warnings: list[str] = Field(default_factory=list)
    explanation: str = ""
    explanation_source: Literal["deterministic", "ollama", "fallback"] = "deterministic"
    explanation_model: str | None = None
    diagnostics: list[str] = Field(default_factory=list)
