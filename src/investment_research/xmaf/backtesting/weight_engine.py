"""
Weight engine — Step 15 (backtesting integration).

Translates a :class:`~investment_research.xmaf.state_machine.nodes.sentiment_node.schemas.SentimentAlphaFactor`
dict (as emitted by ``SentimentNode``) into a signed portfolio weight contribution.

Schema keys consumed
--------------------
``composite_score``     — directional signal, range [-1, 1]
``conviction``          — confidence scalar, range [0, 1]
``contradiction_index`` — modality disagreement penalty, range [0, 1]
``modalities``          — per-modality breakdown (for future Shapley attribution)
``deception``           — deception block (future: bearish override when HIGH risk)
``regime``              — regime context (future: regime-aware max-weight caps)

Effective weight formula
------------------------
::

    W_eff = S × Conv × (1 − C)

where S ∈ [-1, 1], Conv ∈ [0, 1], C ∈ [0, 1].
Clipped to [-max_weight, +max_weight] before returning.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_DEFAULT_MAX_WEIGHT = 0.25


def compute_sentiment_weight(
    sentiment_report: Optional[Dict[str, Any]],
    max_weight: float = _DEFAULT_MAX_WEIGHT,
) -> float:
    """Translate a ``SentimentAlphaFactor`` dict into a signed portfolio weight.

    Parameters
    ----------
    sentiment_report:
        The ``model_dump(mode='json')`` output from a ``SentimentAlphaFactor``.
        Accepts ``None`` or empty dict — returns 0.0 gracefully.
    max_weight:
        Absolute cap on the weight contribution (default 0.25).

    Returns
    -------
    float
        Signed weight in ``[-max_weight, +max_weight]``.
        Positive → long bias; negative → short bias.
    """
    if not sentiment_report:
        logger.debug("compute_sentiment_weight: empty report — returning 0.0")
        return 0.0

    try:
        score         = float(sentiment_report.get("composite_score",    0.0))
        conviction    = float(sentiment_report.get("conviction",         0.0))
        contradiction = float(sentiment_report.get("contradiction_index", 0.0))
    except (TypeError, ValueError) as exc:
        logger.warning("Weight engine: could not parse report fields (%s) — returning 0.0", exc)
        return 0.0

    effective = score * conviction * (1.0 - contradiction)
    capped = max(-max_weight, min(max_weight, effective))

    logger.debug(
        "compute_sentiment_weight: S=%.3f Conv=%.3f C=%.3f → W_eff=%.4f (capped=%.4f)",
        score, conviction, contradiction, effective, capped,
    )
    return capped


def build_weight_vector(
    sentiment_reports: Dict[str, Optional[Dict[str, Any]]],
    max_weight: float = _DEFAULT_MAX_WEIGHT,
) -> Dict[str, float]:
    """Compute per-ticker weight contributions from a batch of sentiment reports.

    Parameters
    ----------
    sentiment_reports:
        Mapping of ``ticker → sentiment_analysis_report`` dict.
    max_weight:
        Per-ticker absolute weight cap.

    Returns
    -------
    Dict[str, float]
        Mapping of ``ticker → effective weight``.
    """
    return {
        ticker: compute_sentiment_weight(report, max_weight)
        for ticker, report in sentiment_reports.items()
    }
