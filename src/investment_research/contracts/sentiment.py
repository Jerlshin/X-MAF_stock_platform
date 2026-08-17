"""
Sentiment Node output contracts — Pydantic v2, closed, strict.

The canonical output of the Sentiment Node is :class:`SentimentAlphaFactor`,
written to ``state["sentiment_analysis_report"]`` via ``.model_dump(mode="json")``.

All sub-models use ``extra="forbid"`` so an unexpected key is a schema bug,
not silent data loss.  All float fields carry ``ge``/``le`` bounds.

Legacy models (:class:`SentimentMetrics`, :class:`SentimentNodeOutput`) are
preserved for backward-compatibility with the current ``engine.py`` and will be
removed when the orchestrator is rewired in roadmap step 13.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# ===========================================================================
# Phase 3.2 — Closed sub-models
# ===========================================================================


class EvidenceAnchor(BaseModel):
    """Ties a narrative claim back to a concrete ingested record.

    Every :class:`NarrativeDriver` must carry at least one anchor, ensuring
    the plain-English narrative cannot reference information that was not
    actually ingested.
    """

    model_config = ConfigDict(extra="forbid")

    source_name: str = Field(
        ...,
        description="Origin platform: 'alpaca' | 'reddit' | 'yfinance' | 'fmp'.",
    )
    source_id: str = Field(
        ...,
        description="Platform-native record ID — must match IngestedSignal.source_id.",
    )
    canonical_url: str = Field(
        ...,
        description="Ground-truth provenance link for audit trail.",
    )
    published_at: datetime = Field(
        ...,
        description="Source publish time (UTC).",
    )
    quote: str = Field(
        ...,
        max_length=280,
        description="The literal trigger text (truncated to 280 chars).",
    )
    speaker_name: Optional[str] = Field(
        default=None,
        description="Author, executive, or Reddit username (None for news wires).",
    )
    speaker_role: Optional[str] = Field(
        default=None,
        description="'CEO' | 'CFO' | 'Analyst' | 'Operator' | None.",
    )


class NarrativeDriver(BaseModel):
    """One causal claim in the interpretability narrative.

    Every driver **must** cite ≥ 1 :class:`EvidenceAnchor`.  Drivers with
    zero anchors are rejected by the narrative validator and never emitted.
    """

    model_config = ConfigDict(extra="forbid")

    claim: str = Field(
        ...,
        description="One-sentence plain-English causal claim.",
    )
    polarity: Literal["bullish", "bearish", "neutral"] = Field(
        ...,
        description="Directional interpretation of this driver.",
    )
    contribution: float = Field(
        ...,
        ge=-1.0,
        le=1.0,
        description="Signed push on the composite score S.",
    )
    trigger_type: Literal[
        "headline",
        "social_engagement",
        "linguistic_hedge",
        "answer_evasion",
        "finbert_prior",
    ] = Field(
        ...,
        description="The signal category that generated this driver.",
    )
    anchors: List[EvidenceAnchor] = Field(
        ...,
        min_length=1,
        description="Evidence references — at least one required.",
    )


class ModalityFactor(BaseModel):
    """Per-modality scoring result after the full cascade + fusion math.

    Stored inside :class:`SentimentAlphaFactor`.modalities for auditing which
    regime weight and precision were actually applied.
    """

    model_config = ConfigDict(extra="forbid")

    score: float = Field(
        ...,
        ge=-1.0,
        le=1.0,
        description="Directional sentiment score s_m ∈ [-1, 1].",
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Modality-level confidence c_m ∈ [0, 1].",
    )
    precision: float = Field(
        ...,
        ge=0.0,
        description="Effective precision τ_m = κ·ω_m^(R)·ρ_bar_m·c_m·log(1+n_m).",
    )
    weight_applied: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Regime modality weight ω_m^(R) that produced this precision.",
    )
    sample_size: int = Field(
        ...,
        ge=0,
        description="Number of signals surviving the cascade for this modality.",
    )


class DeceptionBlock(BaseModel):
    """Output of the transcript side-channel deception analysis pipeline.

    The ``composite_score`` DS ∈ [0, 1] is kept continuous for fusion math
    even though it also maps to the discrete ``risk_level`` band.
    """

    model_config = ConfigDict(extra="forbid")

    composite_score: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Deception Composite Score DS ∈ [0, 1].",
    )
    risk_level: Literal["LOW", "MEDIUM", "HIGH"] = Field(
        ...,
        description="DS mapped to risk band (LOW < 0.33 ≤ MEDIUM < 0.66 ≤ HIGH).",
    )
    axes: Dict[str, float] = Field(
        ...,
        description="Per-axis normalized scores: {'ARD': ..., 'HD': ..., 'UM': ..., 'PD': ..., 'NAR': ...}.",
    )
    flagged_hedges: List[EvidenceAnchor] = Field(
        default_factory=list,
        description="Each detected hedge phrase anchored to its transcript turn.",
    )


class RegimeContext(BaseModel):
    """Snapshot of the market regime that conditioned the modality weight vector.

    Logged into every :class:`SentimentAlphaFactor` so every weight decision
    is fully auditable: the narrative can state exactly which regime produced
    which ω vector.
    """

    model_config = ConfigDict(extra="forbid")

    label: Literal[
        "STABLE_BULL", "STABLE_BEAR", "HIGH_VOL_PANIC", "RECOVERY", "UNKNOWN"
    ] = Field(
        ...,
        description="Regime label read from state['market_regime'].",
    )
    weight_vector: Dict[str, float] = Field(
        ...,
        description="ω^(R) applied: {'news': ..., 'social': ..., 'transcript': ...}.",
    )
    hype_handling: Literal["down_weight", "sign_invert", "neutral"] = Field(
        ...,
        description="How retail hype was treated under this regime.",
    )


class InterpretabilityNarrative(BaseModel):
    """Grounded plain-English explanation accompanying the alpha factor.

    The ``plain_english`` paragraph is generated by the local LLM under a hard
    grounding constraint: the prompt contains only the ``EvidenceAnchor`` set
    and the computed numbers.  A deterministic post-generation validator rejects
    any ticker, name, or numeric claim absent from those anchors.
    """

    model_config = ConfigDict(extra="forbid")

    headline_claim: str = Field(
        ...,
        description="One-line thesis, e.g. 'Bearish, score −0.58, conviction 0.71'.",
    )
    plain_english: str = Field(
        ...,
        description="Grounded synthesized paragraph (LLM-generated, anchor-validated).",
    )
    drivers: List[NarrativeDriver] = Field(
        default_factory=list,
        description="Ordered list of causal drivers, each with evidence anchors.",
    )


class SentimentAlphaFactor(BaseModel):
    """The single object written to ``state['sentiment_analysis_report']``.

    Return value of :class:`SentimentNode.__call__` is always:
    ``{"sentiment_analysis_report": factor.model_dump(mode="json")}``

    All float bounds are enforced by Pydantic; ``validate_assignment=True``
    means any in-place mutation is also validated.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    ticker: str = Field(..., description="Target asset symbol, e.g. 'NVDA'.")
    evaluated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Wall-clock time the node completed (UTC).",
    )
    lookback_days: int = Field(
        ...,
        ge=1,
        le=30,
        description="Lookback window passed by the caller via IngestionRequest.",
    )

    # ── Fusion outputs ───────────────────────────────────────────────────────
    composite_score: float = Field(
        ...,
        ge=-1.0,
        le=1.0,
        description="Precision-weighted fused sentiment score S ∈ [-1, 1].",
    )
    conviction: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Post-dispersion-penalty conviction = (T/(T+λ))·(1-½C).",
    )
    contradiction_index: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Precision-weighted dispersion C of modality scores around S.",
    )

    # ── Provenance ───────────────────────────────────────────────────────────
    modalities: Dict[str, ModalityFactor] = Field(
        ...,
        description="Per-modality breakdown: keys are 'news', 'social', 'transcript'.",
    )
    deception: DeceptionBlock = Field(
        ...,
        description="Transcript deception analysis result (DS, axes, flagged hedges).",
    )
    regime: RegimeContext = Field(
        ...,
        description="Regime snapshot that conditioned the fusion weight vector.",
    )
    narrative: InterpretabilityNarrative = Field(
        ...,
        description="Grounded plain-English explanation with evidence-anchored drivers.",
    )

    schema_version: Literal["1.0"] = Field(
        default="1.0",
        description="Schema version for downstream compatibility checks.",
    )


# ===========================================================================
# Legacy models — kept for backward compatibility with current engine.py
# Remove in roadmap step 13 when the orchestrator is rewired.
# ===========================================================================


class SentimentMetrics(BaseModel):
    """Score/confidence pair used by the pre-fusion payload. See SentimentOutput."""

    score: float = Field(
        ...,
        description="Sentiment score bounded between -1.0 (Highly Bearish) and +1.0 (Highly Bullish).",
    )
    confidence: float = Field(
        ...,
        description="Reliability score from 0.0 to 1.0.",
    )


class SentimentNodeOutput(BaseModel):
    """The pre-fusion sentiment payload shape. Read-compatibility only.

    Superseded by :class:`SentimentAlphaFactor`, which every producer in the
    tree now emits. Nothing constructs this class, and no committed manifest
    carries its shape — `runtime/manifests/*.json` all hold `composite_score`
    and `modalities`.

    It is retained as the written record of a shape the readers still accept.
    `scoring/rules.py` (`_modality_metric`, `aggregate_sentiment_score`,
    `_deception_risk`) and `reporting/render/markdown.py` each fall back to
    these field names when the fused ones are absent, which is what lets a
    manifest written before the fusion engine still replay. That is the same
    read-compatibility promise `MANIFEST_SCHEMA_VERSION` v1 makes, so this is a
    deliberate compatibility path rather than dead code — the earlier note
    scheduling its removal "in step 13" was wrong about that and is gone.
    """

    ticker: str = Field(..., description="The evaluated stock ticker symbol.")
    timestamp_evaluated: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    news_sentiment: SentimentMetrics
    social_sentiment: SentimentMetrics
    transcript_sentiment: SentimentMetrics
    executive_deception_risk: Literal["LOW", "MEDIUM", "HIGH"] = "LOW"
    primary_linguistic_hedges: List[str] = Field(default_factory=list)
    interpretability_drivers: List[str] = Field(default_factory=list)
