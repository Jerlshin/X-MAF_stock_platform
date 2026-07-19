"""
Precision-weighted fusion — Step 9.

Implements the inverse-variance consensus model from architecture §2.2:

    τ_m = κ · ω_m^(R) · ρ̄_m · c_m · log(1 + n_m)

    S   = Σ τ_m · s_m / Σ τ_m          (fused score)
    T   = Σ τ_m                          (total precision)
    Conviction = T / (T + λ)             (saturating confidence)

All log calls use the natural logarithm (base e).  The global scale κ and the
saturation constant λ are read from ``config.py`` and are env-overridable.

Public API
----------
``ModalityInput``          — per-modality inputs to the τ_m formula
``FusionResult``           — outputs: S, Conviction (pre-penalty), T, per-τ dict
``compute_modality_precision`` — single-modality τ_m
``compute_mean_credibility``   — helper: salience-weighted ρ̄_m from raw signals
``fuse``                   — dict of ModalityInputs → FusionResult
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from investment_research.xmaf.state_machine.nodes.sentiment_node.config import KAPPA, LAMBDA

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Input / output types
# ---------------------------------------------------------------------------


@dataclass
class ModalityInput:
    """Everything needed to compute τ_m for one modality.

    The caller (``engine.py``) is responsible for computing ``mean_credibility``
    from the surviving signals before calling :func:`fuse` — the fusion layer
    operates on pre-aggregated scalars only.
    """

    score: float
    """s_m ∈ [−1, 1] — directional sentiment from Tier 2 (or s_transcript)."""

    confidence: float
    """c_m ∈ [0, 1] — LLM self-reported confidence (or DS-derived for transcript)."""

    sample_size: int
    """n_m ≥ 0 — number of surviving signals after the cascade.  Zero → τ = 0."""

    mean_credibility: float
    """ρ̄_m ∈ [0, 1] — salience-weighted mean source_credibility.
    Use :func:`compute_mean_credibility` to derive from raw signals."""

    weight: float
    """ω_m^(R) ∈ [0, 1] — regime-conditioned modality weight from RegimeWeights."""


@dataclass
class FusionResult:
    """Output of :func:`fuse`."""

    score: float
    """S ∈ [−1, 1] — precision-weighted fused directional score."""

    conviction: float
    """T / (T + λ) ∈ [0, 1) — saturating confidence **before** the dispersion
    penalty applied in :mod:`contradiction`.  Post-penalty is ``conviction_penalized``
    on the :class:`~contradiction.ContradictionResult`."""

    total_precision: float
    """T = Σ τ_m — total accumulated evidence weight."""

    precisions: Dict[str, float] = field(default_factory=dict)
    """τ_m per modality name, e.g. ``{"news": 0.73, "social": 0.19, ...}``."""


# ---------------------------------------------------------------------------
# Salience-weighted mean credibility helper
# ---------------------------------------------------------------------------


def compute_mean_credibility(
    credibilities: List[float],
    saliences: List[float],
) -> float:
    """Return the salience-weighted mean source credibility ρ̄_m.

    ρ̄_m = Σ(salience_i · credibility_i) / Σ(salience_i)

    Falls back to the unweighted mean when all saliences are zero.

    Parameters
    ----------
    credibilities:
        ``source_credibility`` values from surviving :class:`IngestedSignal` objects.
    saliences:
        Corresponding ``salience`` values.

    Returns
    -------
    float
        ρ̄_m ∈ [0, 1], or 0.0 on empty input.
    """
    if not credibilities:
        return 0.0
    total_salience = sum(saliences)
    if total_salience <= 0.0:
        return sum(credibilities) / len(credibilities)
    return sum(s * c for s, c in zip(saliences, credibilities)) / total_salience


# ---------------------------------------------------------------------------
# Core precision formula
# ---------------------------------------------------------------------------


def compute_modality_precision(m: ModalityInput, kappa: float = KAPPA) -> float:
    """Compute τ_m for a single modality.

    τ_m = κ · ω_m^(R) · ρ̄_m · c_m · log(1 + n_m)

    Returns 0.0 when sample_size is 0 (modality contributed no survivors).
    Negative or out-of-range inputs are clamped silently; a warning is logged
    if values fall outside expected ranges.

    Parameters
    ----------
    m:
        Pre-aggregated modality scalars.
    kappa:
        Global scale constant κ (default from config).

    Returns
    -------
    float
        τ_m ≥ 0.
    """
    if m.sample_size <= 0:
        return 0.0

    # Clamp inputs that may be slightly out of range due to floating-point
    weight = max(0.0, min(1.0, m.weight))
    rho_bar = max(0.0, min(1.0, m.mean_credibility))
    conf = max(0.0, min(1.0, m.confidence))

    if any(v != getattr(m, f) for v, f in [
        (weight, "weight"), (rho_bar, "mean_credibility"), (conf, "confidence")
    ]):
        logger.warning(
            "ModalityInput values clamped: weight=%.3f→%.3f rho=%.3f→%.3f conf=%.3f→%.3f",
            m.weight, weight, m.mean_credibility, rho_bar, m.confidence, conf,
        )

    tau = kappa * weight * rho_bar * conf * math.log(1.0 + m.sample_size)
    return max(0.0, tau)


# ---------------------------------------------------------------------------
# Multi-modality fusion
# ---------------------------------------------------------------------------


def fuse(
    modalities: Dict[str, ModalityInput],
    kappa: float = KAPPA,
    lambda_: float = LAMBDA,
) -> FusionResult:
    """Fuse all modalities into a single precision-weighted consensus.

    Parameters
    ----------
    modalities:
        Mapping from modality name (``"news"``, ``"social"``, ``"transcript"``)
        to its :class:`ModalityInput`.  Missing or zero-sample modalities
        contribute τ = 0 and are excluded from the weighted average.
    kappa:
        Global scale κ (default from config).
    lambda_:
        Conviction saturation constant λ (default from config).

    Returns
    -------
    FusionResult
        ``score=0.0, conviction=0.0`` when all precisions are zero (no evidence).
        ``degraded`` is NOT set on this result; it is the caller's responsibility
        to interpret zero-precision as a no-signal condition.
    """
    precisions: Dict[str, float] = {}
    for name, m in modalities.items():
        precisions[name] = compute_modality_precision(m, kappa=kappa)

    T = sum(precisions.values())

    if T <= 0.0:
        logger.warning("fuse: all modality precisions are zero — returning neutral.")
        return FusionResult(
            score=0.0,
            conviction=0.0,
            total_precision=0.0,
            precisions=precisions,
        )

    # S = Σ τ_m · s_m / T
    S = sum(precisions[name] * modalities[name].score for name in modalities) / T
    S = max(-1.0, min(1.0, S))  # numerical guard

    # Conviction = T / (T + λ)
    conviction = T / (T + lambda_)

    logger.debug(
        "fuse: T=%.4f S=%.4f Conviction=%.4f | %s",
        T,
        S,
        conviction,
        {n: f"τ={tau:.4f}" for n, tau in precisions.items()},
    )

    return FusionResult(
        score=S,
        conviction=conviction,
        total_precision=T,
        precisions=precisions,
    )
