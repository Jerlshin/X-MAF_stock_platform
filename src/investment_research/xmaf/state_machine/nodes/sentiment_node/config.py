"""
Sentiment Node configuration — all numerical constants, model identifiers, and
the regime weight matrix live here. Every value is env-overridable so that
calibration (step 15 of the roadmap) never requires a code change.

Import pattern: always ``from .config import <CONSTANT>``.
"""

from __future__ import annotations

import os
from typing import Dict

# ---------------------------------------------------------------------------
# Tier 0 — deterministic gate
# ---------------------------------------------------------------------------

LOWTRUST_SALIENCE_FLOOR: float = float(
    os.getenv("LOWTRUST_SALIENCE_FLOOR", "0.50")
)
"""Minimum salience a low-trust social author's post must reach to survive the
Tier 0 gate.  A viral low-trust post (salience ≥ floor) is kept because
virality itself is a market-moving event.  Below floor it is pure bot noise."""

# ---------------------------------------------------------------------------
# Tier 1 — FinBERT asymmetric confidence thresholds
# ---------------------------------------------------------------------------

FINBERT_THRESHOLD_NEWS: float = float(
    os.getenv("FINBERT_THRESHOLD_NEWS", "0.60")
)
"""τ_finbert for news modality.  Clean prose from institutional sources needs
a lower bar; a 0.60-confidence POS/NEG verdict is already meaningful."""

FINBERT_THRESHOLD_SOCIAL: float = float(
    os.getenv("FINBERT_THRESHOLD_SOCIAL", "0.75")
)
"""τ_finbert for social modality.  Noisier text demands higher confidence
before we spend LLM compute on it."""

# Near-duplicate collapse (single-link clustering on MiniLM cosine distance)
DUP_COSINE_THRESHOLD: float = float(
    os.getenv("DUP_COSINE_THRESHOLD", "0.92")
)

# ---------------------------------------------------------------------------
# Tier 2 / Tier T2 — local LLM inference
# ---------------------------------------------------------------------------

TIER2_LLM_URL: str = os.getenv(
    "SENTIMENT_LLM_URL", "http://localhost:11434/api/generate"
)
TIER2_LLM_MODEL: str = os.getenv("SENTIMENT_LLM_MODEL", "qwen2.5:7b")
LLM_API_KEY: str = os.getenv("LLM_API_KEY", "")

# ---------------------------------------------------------------------------
# Deception Composite Score (DS) — transcript side-channel
# ---------------------------------------------------------------------------

DS_LOW_THRESHOLD: float = 0.33
"""DS below this → LOW risk band."""

DS_HIGH_THRESHOLD: float = 0.66
"""DS above this → HIGH risk band.  Between the two → MEDIUM."""

DS_ESCALATION_THRESHOLD: float = float(
    os.getenv("DS_ESCALATION_THRESHOLD", "0.50")
)
"""τ_ds — only transcript segments with DS ≥ this are escalated to Tier T2
LLM confirmation.  Below τ_ds, the deterministic score is trusted as-is."""

DS_AXIS_WEIGHTS: Dict[str, float] = {
    "ARD": 0.30,  # Answer Relevance Decay — primary innovation
    "HD":  0.25,  # Hedge Density
    "UM":  0.20,  # Uncertainty / Modal Density
    "PD":  0.15,  # Pronoun Deflection + passive-voice ratio
    "NAR": 0.10,  # Non-Answer Ratio
}
"""Weights for the five deception axes.  Must sum to 1.0.

DS = 0.30*ARD_hat + 0.25*HD_hat + 0.20*UM_hat + 0.15*PD_hat + 0.10*NAR_hat
"""

assert abs(sum(DS_AXIS_WEIGHTS.values()) - 1.0) < 1e-9, (
    "DS_AXIS_WEIGHTS must sum to 1.0"
)

# ---------------------------------------------------------------------------
# Precision-weighted fusion constants (Phase 2.2)
# ---------------------------------------------------------------------------

KAPPA: float = float(os.getenv("FUSION_KAPPA", "1.0"))
"""Global precision scale κ in τ_m = κ · ω_m^(R) · ρ_bar_m · c_m · log(1+n_m)."""

LAMBDA: float = float(os.getenv("FUSION_LAMBDA", "3.0"))
"""Conviction saturation constant λ.
Conviction = T / (T + λ).  Higher λ → slower saturation → more conservative."""

# ---------------------------------------------------------------------------
# Regime weight matrix (Phase 2.4)
# ---------------------------------------------------------------------------

REGIME_WEIGHT_MATRIX: Dict[str, Dict[str, object]] = {
    "STABLE_BULL": {
        "news":       0.40,
        "social":     0.35,
        "transcript": 0.25,
        "hype_handling": "down_weight",
    },
    "STABLE_BEAR": {
        "news":       0.45,
        "social":     0.20,
        "transcript": 0.35,
        "hype_handling": "down_weight",
    },
    "HIGH_VOL_PANIC": {
        "news":       0.50,
        "social":     0.10,
        "transcript": 0.40,
        "hype_handling": "sign_invert",
    },
    "RECOVERY": {
        "news":       0.42,
        "social":     0.30,
        "transcript": 0.28,
        "hype_handling": "neutral",
    },
    "UNKNOWN": {
        "news":       0.45,
        "social":     0.25,
        "transcript": 0.30,
        "hype_handling": "down_weight",
    },
}
"""Regime → (ω_news, ω_social, ω_transcript, hype_handling).

Transcript weight rises with volatility: in a panic an evasive management
team is a far stronger short signal.  ``hype_handling = "sign_invert"`` means
retail-hype social signal is treated as a contrarian fade under HIGH_VOL_PANIC.
"""

# ---------------------------------------------------------------------------
# Model identifiers
# ---------------------------------------------------------------------------

FINBERT_MODEL_ID: str = os.getenv("FINBERT_MODEL_ID", "ProsusAI/finbert")
EMBEDDING_MODEL_ID: str = os.getenv(
    "EMBEDDING_MODEL_ID", "sentence-transformers/all-MiniLM-L6-v2"
)
SPACY_MODEL: str = os.getenv("SPACY_MODEL", "en_core_web_sm")
