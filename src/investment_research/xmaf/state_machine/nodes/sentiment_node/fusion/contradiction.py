"""
Contradiction, sign-disagreement, and Hype Gate — Step 10.

Implements three quantities from architecture §2.3:

    C   = sqrt( Σ τ_m·(s_m − S)² / Σ τ_m )          ∈ [0, 1]

    D_IR = ½·|sgn(s_news) − sgn(s_social)| · min(|s_news|, |s_social|)

    H   = velocity · f_lowtrust · (1 − ρ_news)

When the Hype Gate fires (H ≥ threshold AND D_IR > 0 AND s_social > 0 AND
s_news ≤ 0), the social modality is adjusted before C is computed:

  - 'down_weight'  → τ_social  ×= max(0, 1 − H)
  - 'sign_invert'  → s_social   = −s_social ; τ_social ×= 0.5
  - 'neutral'      → no change

The dispersion penalty on Conviction is applied here, not in precision_fusion:

    Conviction' = Conviction_adj · (1 − ½·C)

So the flow inside :func:`evaluate_contradiction` is:

    raw τ / s  →  [hype adjustment]  →  re-compute S_adj, T_adj, Conv_adj
                →  compute C  →  penalty  →  ContradictionResult

Public API
----------
``HypeInputs``           — engagement statistics needed for H
``ContradictionResult``  — C, D_IR, H, fire flag, post-penalty Conviction,
                            adjusted τ and s dicts
``compute_d_ir``         — sign-disagreement scalar
``compute_hype_score``   — H from HypeInputs
``evaluate_contradiction`` — full pipeline → ContradictionResult
"""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field
from typing import Dict, Literal

from investment_research.xmaf.state_machine.nodes.sentiment_node.config import LAMBDA

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Hype Gate threshold (env-overridable, not in Appendix — calibrated at step 15)
# ---------------------------------------------------------------------------

HYPE_GATE_THRESHOLD: float = float(os.getenv("HYPE_GATE_THRESHOLD", "0.25"))
"""H must exceed this to trigger the hype adjustment.  0.25 means velocity,
f_lowtrust, and lack-of-cover must jointly produce a product ≥ 0.25."""

# ---------------------------------------------------------------------------
# Input types
# ---------------------------------------------------------------------------


@dataclass
class HypeInputs:
    """Engagement-side statistics needed to compute the Hype Gate score H.

    All values are expected to be normalised to [0, 1] by the caller.
    Engine.py derives these from the surviving social :class:`IngestedSignal` set.
    """

    engagement_velocity: float
    """Δengagement / Δt — normalised social engagement growth rate.
    E.g. (max_raw_engagement − baseline) / baseline, clamped to [0, 1].
    Zero when no social signals are present."""

    lowtrust_fraction: float
    """f_lowtrust — fraction of social signals from ``author_is_low_trust=True``
    authors.  Zero means all social signals come from credible authors."""

    news_mean_credibility: float
    """ρ_news — mean ``source_credibility`` of surviving news signals.
    Used as the 'institutional cover' proxy: high credibility ⇒ (1 − ρ_news) low
    ⇒ Hype Gate is suppressed even when social is noisy."""


# ---------------------------------------------------------------------------
# Output type
# ---------------------------------------------------------------------------


@dataclass
class ContradictionResult:
    """Full output of :func:`evaluate_contradiction`."""

    contradiction_index: float
    """C ∈ [0, 1] — precision-weighted dispersion of modality scores around S."""

    conviction_penalized: float
    """Conviction' = Conviction_adj · (1 − ½·C) ∈ [0, 1)."""

    d_ir: float
    """D_IR ∈ [0, 1] — institutional-vs-retail sign disagreement magnitude."""

    hype_score: float
    """H = velocity · f_lowtrust · (1 − ρ_news) ∈ [0, 1]."""

    hype_fired: bool
    """True when H ≥ threshold AND D_IR > 0 AND s_social > 0 AND s_news ≤ 0."""

    adjusted_score: float
    """S_adj — fused score recomputed after hype adjustment."""

    adjusted_precisions: Dict[str, float] = field(default_factory=dict)
    """τ after hype adjustment (τ_social may be reduced or τ_social unmodified)."""

    adjusted_scores: Dict[str, float] = field(default_factory=dict)
    """s after hype adjustment (s_social may be sign-flipped under sign_invert)."""


# ---------------------------------------------------------------------------
# Core primitives
# ---------------------------------------------------------------------------


def _sgn(x: float) -> int:
    """Mathematical sign function: 1 if x > 0, −1 if x < 0, 0 if x == 0."""
    if x > 0.0:
        return 1
    if x < 0.0:
        return -1
    return 0


def compute_d_ir(s_news: float, s_social: float) -> float:
    """Compute the institutional-vs-retail sign-disagreement index D_IR.

    D_IR = ½ · |sgn(s_news) − sgn(s_social)| · min(|s_news|, |s_social|)

    Interpretation:
      0.0  — same sign (or one score is exactly 0)
      > 0  — opposing signs; magnitude scales with the weaker of the two signals

    Parameters
    ----------
    s_news:
        Fused news modality score ∈ [−1, 1].
    s_social:
        Fused social modality score ∈ [−1, 1].

    Returns
    -------
    float
        D_IR ∈ [0, 1].
    """
    sign_diff = abs(_sgn(s_news) - _sgn(s_social))  # 0, 1, or 2
    magnitude = min(abs(s_news), abs(s_social))
    return 0.5 * sign_diff * magnitude


def compute_hype_score(inputs: HypeInputs) -> float:
    """Compute the Hype Gate score H.

    H = engagement_velocity · f_lowtrust · (1 − ρ_news)

    High H indicates rapid retail engagement growth (velocity), dominated by
    low-trust authors (f_lowtrust), with no institutional corroboration
    (1 − ρ_news high).  H ∈ [0, 1] given normalised inputs.

    Parameters
    ----------
    inputs:
        Pre-normalised engagement statistics from the social signal set.

    Returns
    -------
    float
        H ∈ [0, 1], clipped against that range as a numerical guard.
    """
    h = (
        max(0.0, min(1.0, inputs.engagement_velocity))
        * max(0.0, min(1.0, inputs.lowtrust_fraction))
        * max(0.0, min(1.0, 1.0 - inputs.news_mean_credibility))
    )
    return h


# ---------------------------------------------------------------------------
# Contradiction index (internal helper)
# ---------------------------------------------------------------------------


def _compute_c(
    scores: Dict[str, float],
    precisions: Dict[str, float],
    fused_score: float,
) -> float:
    """Precision-weighted standard deviation of modality scores around S.

    C = sqrt( Σ τ_m·(s_m − S)² / Σ τ_m )

    Returns 0.0 when total precision is zero.
    """
    T = sum(precisions.values())
    if T <= 0.0:
        return 0.0
    weighted_var = sum(
        precisions.get(m, 0.0) * (s - fused_score) ** 2
        for m, s in scores.items()
    ) / T
    return min(1.0, math.sqrt(max(0.0, weighted_var)))


# ---------------------------------------------------------------------------
# Hype Gate adjustment
# ---------------------------------------------------------------------------


def _apply_hype_adjustment(
    scores: Dict[str, float],
    precisions: Dict[str, float],
    hype_score: float,
    hype_handling: Literal["down_weight", "sign_invert", "neutral"],
) -> tuple[Dict[str, float], Dict[str, float]]:
    """Return (adjusted_scores, adjusted_precisions) after applying the hype policy.

    Inputs are copied — originals are not mutated.

    Policies
    --------
    'down_weight'
        τ_social ×= max(0, 1 − H).  Reduces social precision in proportion to
        hype intensity while keeping the sign of s_social intact.
    'sign_invert'
        s_social ← −s_social (treat retail euphoria as a contrarian fade) AND
        τ_social ×= 0.5 (halved — the inversion itself is uncertain).
    'neutral'
        No change.
    """
    adj_s = dict(scores)
    adj_tau = dict(precisions)

    if hype_handling == "down_weight":
        factor = max(0.0, 1.0 - hype_score)
        adj_tau["social"] = adj_tau.get("social", 0.0) * factor
        logger.info(
            "Hype Gate [down_weight]: τ_social ×= %.4f (H=%.3f)", factor, hype_score
        )

    elif hype_handling == "sign_invert":
        adj_s["social"] = -adj_s.get("social", 0.0)
        adj_tau["social"] = adj_tau.get("social", 0.0) * 0.5
        logger.info(
            "Hype Gate [sign_invert]: s_social flipped to %.3f, τ_social halved (H=%.3f)",
            adj_s["social"],
            hype_score,
        )

    return adj_s, adj_tau


# ---------------------------------------------------------------------------
# Main public function
# ---------------------------------------------------------------------------


def evaluate_contradiction(
    modality_scores: Dict[str, float],
    precisions: Dict[str, float],
    raw_conviction: float,
    hype_inputs: HypeInputs,
    hype_handling: Literal["down_weight", "sign_invert", "neutral"] = "down_weight",
    lambda_: float = LAMBDA,
    hype_threshold: float = HYPE_GATE_THRESHOLD,
) -> ContradictionResult:
    """Full contradiction + Hype Gate pipeline.

    Order of operations:
      1. Compute D_IR and H from raw inputs.
      2. Determine whether the Hype Gate fires.
      3. Apply hype adjustment to τ_social / s_social if needed.
      4. Re-compute S_adj, T_adj, Conviction_adj with adjusted values.
      5. Compute C (contradiction index) with adjusted values.
      6. Apply Conviction dispersion penalty: Conviction' = Conv_adj · (1 − ½C).
      7. Return :class:`ContradictionResult`.

    The Hype Gate fires when ALL of the following hold:
      - H ≥ hype_threshold
      - D_IR > 0  (news and social have opposing signs)
      - s_social > 0  (retail is bullish)
      - s_news ≤ 0  (institutional is not bullish)

    This precisely captures the "meme-pump against institutional sentiment" failure
    mode described in architecture §2.3.

    Parameters
    ----------
    modality_scores:
        ``{modality: s_m}`` — Tier 2 / transcript directional scores.
    precisions:
        ``{modality: τ_m}`` — as computed by :func:`~precision_fusion.fuse`.
    raw_conviction:
        ``T / (T + λ)`` from :class:`~precision_fusion.FusionResult` (used only
        if no hype adjustment is needed; otherwise re-derived from T_adj).
    hype_inputs:
        Engagement statistics for the Hype Gate.
    hype_handling:
        Regime hype policy from :class:`~regime_weights.RegimeWeights`.
    lambda_:
        Conviction saturation constant λ (from config by default).
    hype_threshold:
        H must exceed this to trigger adjustment (default 0.25).

    Returns
    -------
    ContradictionResult
    """
    # ── 1. Primitive signals ─────────────────────────────────────────────────
    s_news = modality_scores.get("news", 0.0)
    s_social = modality_scores.get("social", 0.0)
    d_ir = compute_d_ir(s_news, s_social)
    h = compute_hype_score(hype_inputs)

    # ── 2. Fire condition ────────────────────────────────────────────────────
    hype_fired = (
        h >= hype_threshold
        and d_ir > 0.0
        and s_social > 0.0
        and s_news <= 0.0
    )

    if hype_fired:
        logger.info(
            "Hype Gate FIRED: H=%.3f D_IR=%.3f s_social=%.3f s_news=%.3f policy=%s",
            h, d_ir, s_social, s_news, hype_handling,
        )

    # ── 3. Hype adjustment ───────────────────────────────────────────────────
    if hype_fired and hype_handling != "neutral":
        adj_scores, adj_tau = _apply_hype_adjustment(
            modality_scores, precisions, h, hype_handling
        )
    else:
        adj_scores = dict(modality_scores)
        adj_tau = dict(precisions)

    # ── 4. Re-compute S_adj, T_adj, Conviction_adj ──────────────────────────
    T_adj = sum(adj_tau.values())

    if T_adj <= 0.0:
        logger.warning("evaluate_contradiction: adjusted T=0, returning neutral.")
        return ContradictionResult(
            contradiction_index=0.0,
            conviction_penalized=0.0,
            d_ir=d_ir,
            hype_score=h,
            hype_fired=hype_fired,
            adjusted_score=0.0,
            adjusted_precisions=adj_tau,
            adjusted_scores=adj_scores,
        )

    S_adj = sum(adj_tau[m] * adj_scores.get(m, 0.0) for m in adj_tau) / T_adj
    S_adj = max(-1.0, min(1.0, S_adj))

    conviction_adj = T_adj / (T_adj + lambda_)

    # ── 5. Contradiction index C ─────────────────────────────────────────────
    C = _compute_c(adj_scores, adj_tau, S_adj)

    # ── 6. Conviction dispersion penalty ────────────────────────────────────
    conviction_penalized = conviction_adj * (1.0 - 0.5 * C)
    conviction_penalized = max(0.0, min(1.0, conviction_penalized))

    logger.info(
        "Contradiction: C=%.4f D_IR=%.3f H=%.3f fired=%s "
        "S_adj=%.4f Conv_adj=%.4f Conv_penalized=%.4f",
        C, d_ir, h, hype_fired, S_adj, conviction_adj, conviction_penalized,
    )

    return ContradictionResult(
        contradiction_index=C,
        conviction_penalized=conviction_penalized,
        d_ir=d_ir,
        hype_score=h,
        hype_fired=hype_fired,
        adjusted_score=S_adj,
        adjusted_precisions=adj_tau,
        adjusted_scores=adj_scores,
    )
