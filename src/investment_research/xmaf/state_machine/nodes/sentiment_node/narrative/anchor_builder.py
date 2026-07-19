"""
Anchor builder — Step 11.

Converts raw :class:`IngestedSignal` objects and Tier 2 evidence indices into
:class:`EvidenceAnchor` objects that satisfy the schema's ``min_length=1``
constraint on every :class:`NarrativeDriver`.

The key invariant maintained here: every NarrativeDriver that reaches the
synthesizer has at least one anchor that traces back to a real, ingested record
with a canonical_url.  Drivers with no traceable anchors are silently dropped —
they cannot appear in the output without source provenance.

Public API
----------
``build_anchor``               — IngestedSignal → EvidenceAnchor
``build_anchors_from_indices`` — AnnotatedSignal list + evidence_idx → anchors
``build_modality_narrative_drivers`` — Tier2Result → NarrativeDriver list
``build_deception_anchor``     — DeceptionScore + transcript IngestedSignal → anchor
"""

from __future__ import annotations

import logging
from typing import Dict, List, Literal

from investment_research.xmaf.connectors.schemas import IngestedSignal
from investment_research.xmaf.state_machine.nodes.sentiment_node.cascade.tier1_finbert import AnnotatedSignal
from investment_research.xmaf.state_machine.nodes.sentiment_node.cascade.tier2_llm import Tier2Result
from investment_research.xmaf.state_machine.nodes.sentiment_node.schemas import EvidenceAnchor, NarrativeDriver
from investment_research.xmaf.state_machine.nodes.sentiment_node.transcripts.answer_relevance import DeceptionScore

logger = logging.getLogger(__name__)


def build_anchor(signal: IngestedSignal, quote: str = "") -> EvidenceAnchor:
    """Build a single :class:`EvidenceAnchor` from a raw ingested signal.

    Parameters
    ----------
    signal:
        The source signal.  ``canonical_url`` and ``published_at`` are required
        by the schema and must already be present (enforced upstream by ingestion).
    quote:
        Trigger text snippet.  Defaults to the headline/body prefix if omitted.

    Returns
    -------
    EvidenceAnchor
    """
    quote_text = (quote or signal.title or signal.body).strip()[:280]
    return EvidenceAnchor(
        source_name=signal.source_name,
        source_id=signal.source_id,
        canonical_url=signal.canonical_url,
        published_at=signal.published_at,
        quote=quote_text,
        speaker_name=signal.speaker_name,
        speaker_role=signal.speaker_role,
    )


def build_anchors_from_indices(
    annotated: List[AnnotatedSignal],
    evidence_idx: List[int],
) -> List[EvidenceAnchor]:
    """Build anchors from Tier 2 ``evidence_idx`` pointers into an annotated list.

    Indices outside ``[0, len(annotated))`` are silently skipped — they were
    already filtered in :func:`~cascade.tier2_llm._validate_drivers` but a
    second guard here protects against any edge case.

    Parameters
    ----------
    annotated:
        The ordered list of :class:`AnnotatedSignal` objects passed to Tier 2.
    evidence_idx:
        The validated index list from a :class:`~cascade.tier2_llm.Tier2Driver`.

    Returns
    -------
    List[EvidenceAnchor]
        May be empty if all indices were out of range.
    """
    anchors: List[EvidenceAnchor] = []
    seen_ids: set = set()
    for idx in evidence_idx:
        if not (0 <= idx < len(annotated)):
            continue
        sig = annotated[idx].signal
        if sig.source_id in seen_ids:
            continue
        seen_ids.add(sig.source_id)
        anchors.append(build_anchor(sig, quote=sig.title or sig.body[:280]))
    return anchors


def build_modality_narrative_drivers(
    annotated: List[AnnotatedSignal],
    tier2_result: Tier2Result,
    modality_score: float,
    modality: Literal["news", "social"],
) -> List[NarrativeDriver]:
    """Convert a :class:`Tier2Result` into schema-compliant :class:`NarrativeDriver` objects.

    Each driver's ``contribution`` is estimated as the polarity-signed share of
    the modality's directional score split evenly across drivers.  Exact
    Shapley-style per-driver attribution is deferred to step 15 calibration.

    Drivers with no traceable anchor indices are silently dropped.

    Parameters
    ----------
    annotated:
        Tier 1 survivors for this modality (used to resolve evidence indices).
    tier2_result:
        LLM output for this modality.
    modality_score:
        The aggregate score ``s_m`` for this modality (used for contribution scaling).
    modality:
        ``"news"`` or ``"social"`` — determines the ``trigger_type``.

    Returns
    -------
    List[NarrativeDriver]
    """
    trigger_map: Dict[str, str] = {
        "news": "headline",
        "social": "social_engagement",
    }
    trigger = trigger_map.get(modality, "headline")
    n_drivers = max(1, len(tier2_result.key_drivers))

    drivers: List[NarrativeDriver] = []
    for d in tier2_result.key_drivers:
        anchors = build_anchors_from_indices(annotated, d.evidence_idx)
        if not anchors:
            logger.debug(
                "Driver dropped (no anchor resolved): %s", d.claim[:60]
            )
            continue

        polarity_sign = 1.0 if d.polarity == "bullish" else (-1.0 if d.polarity == "bearish" else 0.0)
        contribution = polarity_sign * abs(modality_score) / n_drivers
        contribution = max(-1.0, min(1.0, contribution))

        drivers.append(
            NarrativeDriver(
                claim=d.claim,
                polarity=d.polarity,
                contribution=contribution,
                trigger_type=trigger,  # type: ignore[arg-type]
                anchors=anchors,
            )
        )
    return drivers


def build_deception_anchor(
    transcript_signal: IngestedSignal,
    deception: DeceptionScore,
) -> EvidenceAnchor:
    """Build a single evidence anchor summarising the deception analysis.

    Used to populate :class:`~schemas.DeceptionBlock`.flagged_hedges and to
    give the narrative synthesizer a grounded reference for the DS score.
    """
    quote = (
        f"DS={deception.ds:.2f} risk={deception.risk_level} "
        f"HD={deception.axes_raw.get('HD', 0):.1f} "
        f"ARD={deception.axes_raw.get('ARD', 0):.2f}"
    )[:280]
    return build_anchor(transcript_signal, quote=quote)
