"""
Tier 0 — deterministic Group-C gate (zero model cost).

Gate equation (§1.2 of the architecture):

    keep(x) = is_substantive ∧ is_english ∧ is_ticker_resolved ∧ G_src(x)

Source-specific guard G_src:

    Social   → drop if (author_is_low_trust AND salience < τ_lowtrust_floor)
               Viral low-trust posts (salience ≥ floor) are *kept* because
               virality is itself a market-moving event regardless of author
               quality.  Quiet low-trust posts are pure bot noise.

    News     → keep all that pass the three base flags (institutional
               credibility prior is already baked into source_credibility).

    Transcript → bypass entirely; routed to the deterministic side-channel
               (transcript segmenter) and never filtered here.

Expected throughput: ~40 % of the incoming volume is dropped at this stage
before any model is touched.
"""

from __future__ import annotations

import logging
from typing import List, Tuple

from investment_research.xmaf.connectors.schemas import ContentType, IngestedSignal
from investment_research.xmaf.state_machine.nodes.sentiment_node.config import LOWTRUST_SALIENCE_FLOOR

logger = logging.getLogger(__name__)


def apply_tier0_gate(
    signals: List[IngestedSignal],
    lowtrust_salience_floor: float = LOWTRUST_SALIENCE_FLOOR,
) -> Tuple[List[IngestedSignal], int]:
    """Apply the deterministic Group-C gate to an incoming signal stream.

    Parameters
    ----------
    signals:
        Raw list of :class:`~investment_research.xmaf.connectors.schemas.IngestedSignal` objects
        as produced by ``UnifiedDataFeeder``.
    lowtrust_salience_floor:
        Override for ``τ_lowtrust_floor``; defaults to the value in
        ``config.py``.  Passed explicitly so callers can vary it in tests
        without monkey-patching the module.

    Returns
    -------
    survivors:
        Signals that passed all gate conditions (includes all transcripts).
    n_dropped:
        Count of signals removed at this stage (excludes transcripts, which
        are never dropped here).
    """
    survivors: List[IngestedSignal] = []
    n_dropped = 0

    for x in signals:
        # ── Transcripts bypass the gate and go straight to the side-channel ──
        if x.content_type == ContentType.CORPORATE_TRANSCRIPT:
            survivors.append(x)
            continue

        # ── Base boolean flags (§1.1 Group C) ────────────────────────────────
        if not x.is_substantive:
            n_dropped += 1
            logger.debug("Tier0 drop [!is_substantive]: %s", x.source_id)
            continue
        if not x.is_english:
            n_dropped += 1
            logger.debug("Tier0 drop [!is_english]: %s", x.source_id)
            continue
        if not x.is_ticker_resolved:
            n_dropped += 1
            logger.debug("Tier0 drop [!is_ticker_resolved]: %s", x.source_id)
            continue

        # ── Source-specific guard G_src ───────────────────────────────────────
        if x.content_type == ContentType.SOCIAL_POST:
            if x.author_is_low_trust and x.salience < lowtrust_salience_floor:
                n_dropped += 1
                logger.debug(
                    "Tier0 drop [low_trust+low_salience=%.3f]: %s",
                    x.salience,
                    x.source_id,
                )
                continue
        # NEWS_SHORT / DOCUMENT_OCR — no additional guard beyond base flags.

        survivors.append(x)

    if signals:
        pct_dropped = 100.0 * n_dropped / len(signals)
        logger.info(
            "Tier 0 gate: %d/%d dropped (%.1f %%), %d survivors.",
            n_dropped,
            len(signals),
            pct_dropped,
            len(survivors),
        )
    else:
        logger.info("Tier 0 gate: empty input stream.")

    return survivors, n_dropped
