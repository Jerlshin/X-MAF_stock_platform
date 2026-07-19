"""
Regime weight adapter — Step 8.

Maps a market regime label to its pre-configured modality weight vector
ω^(R) = (ω_news, ω_social, ω_transcript) plus the hype-handling toggle.

The weight matrix lives in ``config.REGIME_WEIGHT_MATRIX`` so calibration
never requires a code change.  An absent or unrecognised regime label silently
falls back to ``UNKNOWN`` — the pipeline is always defined.

Public API
----------
``RegimeWeights``      — frozen dataclass carrying the extracted weight vector
``get_regime_weights`` — label → RegimeWeights (pure lookup)
``weights_from_state`` — GraphState["market_regime"] dict → RegimeWeights
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, Literal, Optional

from investment_research.xmaf.state_machine.nodes.sentiment_node.config import REGIME_WEIGHT_MATRIX

logger = logging.getLogger(__name__)

HypeHandling = Literal["down_weight", "sign_invert", "neutral"]

_VALID_LABELS = frozenset(REGIME_WEIGHT_MATRIX.keys())


@dataclass(frozen=True)
class RegimeWeights:
    """Extracted weight vector and hype policy for one market regime."""

    label: str
    """One of STABLE_BULL | STABLE_BEAR | HIGH_VOL_PANIC | RECOVERY | UNKNOWN."""

    omega_news: float
    """ω_news^(R) — regime-conditioned weight for the news modality."""

    omega_social: float
    """ω_social^(R) — regime-conditioned weight for the social modality."""

    omega_transcript: float
    """ω_transcript^(R) — regime-conditioned weight for the transcript modality."""

    hype_handling: HypeHandling
    """Policy applied when the Hype Gate fires:
      - 'down_weight'  — reduce τ_social proportionally to H
      - 'sign_invert'  — flip s_social sign and halve τ_social (contrarian fade)
      - 'neutral'      — no hype adjustment
    """

    @property
    def as_dict(self) -> Dict[str, float]:
        """Return {news: ω, social: ω, transcript: ω} for logging / serialisation."""
        return {
            "news":       self.omega_news,
            "social":     self.omega_social,
            "transcript": self.omega_transcript,
        }

    def omega(self, modality: str) -> float:
        """Look up ω by modality name; returns 0.0 for unknown modalities."""
        return self.as_dict.get(modality, 0.0)


def get_regime_weights(label: str = "UNKNOWN") -> RegimeWeights:
    """Return the :class:`RegimeWeights` for ``label``.

    Falls back to ``UNKNOWN`` if the label is unrecognised, so callers never
    receive a ``KeyError`` even when a new regime is added upstream before the
    weight matrix is updated.

    Parameters
    ----------
    label:
        Regime label from ``state["market_regime"]["label"]``.

    Returns
    -------
    RegimeWeights
        Frozen dataclass with ω vector and hype policy.
    """
    if label not in _VALID_LABELS:
        if label:
            logger.warning(
                "Regime label %r not in weight matrix — defaulting to UNKNOWN.", label
            )
        label = "UNKNOWN"

    row = REGIME_WEIGHT_MATRIX[label]
    return RegimeWeights(
        label=label,
        omega_news=float(row["news"]),
        omega_social=float(row["social"]),
        omega_transcript=float(row["transcript"]),
        hype_handling=str(row["hype_handling"]),  # type: ignore[arg-type]
    )


def weights_from_state(
    market_regime: Optional[Dict[str, Any]],
) -> RegimeWeights:
    """Extract regime weights from the raw ``state["market_regime"]`` dict.

    Reads the ``label`` key.  If the dict is absent, empty, or the label is
    missing, returns the ``UNKNOWN`` weights — making the fusion layer safe to
    call even before the Regime Node has written to the state.

    Parameters
    ----------
    market_regime:
        ``state["market_regime"]`` — a ``RegimeState``-shaped dict or ``None``.

    Returns
    -------
    RegimeWeights
        Resolved weights for the current (or fallback) regime.
    """
    if not market_regime or not isinstance(market_regime, dict):
        logger.debug("market_regime absent — using UNKNOWN weights.")
        return get_regime_weights("UNKNOWN")

    label = str(market_regime.get("label", "UNKNOWN")).strip().upper()
    # Normalise common aliases that may appear before enum constraints are enforced
    label = label.replace(" ", "_")
    return get_regime_weights(label)
