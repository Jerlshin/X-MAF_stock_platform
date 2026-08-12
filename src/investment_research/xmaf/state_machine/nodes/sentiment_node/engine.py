"""
SentimentNode orchestrator — Step 13 (engine.py rewire).

This module is the single entry point for the LangGraph sentiment node.
``SentimentNode.__call__(state)`` drives the full pipeline:

    Tier 0 gate  →  Tier 1 FinBERT  →  Tier 2 LLM scoring
                                    ↕
               Transcript side-channel (segmenter → DS → Tier T2)
                                    ↓
           Regime weights  →  Precision fusion  →  Contradiction / Hype Gate
                                    ↓
                       Anchor builder  →  Narrative synthesizer
                                    ↓
                         SentimentAlphaFactor  →  state dict

Graceful-degradation invariant: every sub-tier catches its own exceptions and
returns a neutral contribution.  The outer ``__call__`` wraps ``_run`` in a
broad try/except so the LangGraph thread NEVER receives an unhandled exception
from this node.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from investment_research.xmaf.connectors.schemas import ContentType, IngestedSignal
from investment_research.xmaf.state_machine.nodes.sentiment_node.cascade.tier0_gate import apply_tier0_gate
from investment_research.xmaf.state_machine.nodes.sentiment_node.cascade.tier1_finbert import (
    AnnotatedSignal,
    apply_tier1_finbert,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.cascade.tier2_llm import (
    Tier2Result,
    run_qa_evasion_check,
    run_tier2_scoring,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.config import (
    DS_AXIS_WEIGHTS,
    DS_ESCALATION_THRESHOLD,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.fusion.contradiction import (
    HypeInputs,
    evaluate_contradiction,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.fusion.precision_fusion import (
    ModalityInput,
    compute_mean_credibility,
    fuse,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.fusion.regime_weights import (
    RegimeWeights,
    weights_from_state,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.narrative.anchor_builder import (
    build_deception_anchor,
    build_modality_narrative_drivers,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.narrative.synthesizer import (
    synthesize_narrative,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.schemas import (
    DeceptionBlock,
    EvidenceAnchor,
    ModalityFactor,
    NarrativeDriver,
    RegimeContext,
    SentimentAlphaFactor,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.transcripts.answer_relevance import (
    DeceptionScore,
    compute_deception_composite,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.transcripts.segmenter import (
    segment_transcript,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Zero-deception sentinel (used when no transcripts are present)
# ---------------------------------------------------------------------------

_ZERO_DECEPTION = DeceptionScore(
    ds=0.0,
    risk_level="LOW",
    s_transcript=0.0,
    axes_raw={k: 0.0 for k in DS_AXIS_WEIGHTS},
    axes_normalized={k: 0.0 for k in DS_AXIS_WEIGHTS},
    qa_pair_count=0,
)


# ---------------------------------------------------------------------------
# Content-type routing helper
# ---------------------------------------------------------------------------

def _is_ct(sig: IngestedSignal, ct: ContentType) -> bool:
    """True if sig.content_type matches ct (handles enum or string storage)."""
    return sig.content_type == ct or sig.content_type == ct.value


# ---------------------------------------------------------------------------
# Hype Gate input computation
# ---------------------------------------------------------------------------

def _compute_hype_inputs(
    social_raw: List[IngestedSignal],
    social_ann: List[AnnotatedSignal],
    news_ann: List[AnnotatedSignal],
) -> HypeInputs:
    """Derive the three engagement statistics needed by the Hype Gate.

    engagement_velocity
        Normalised peak raw_engagement from surviving social signals.
        Uses ``x / (1 + x)`` sigmoid to map unbounded engagement to [0, 1].

    lowtrust_fraction
        Fraction of the *raw* (pre-Tier-0) social stream flagged as low-trust.
        We use the raw stream rather than survivors so that the hype gate is
        not blind-folded by the very filter it is meant to adjudicate.

    news_mean_credibility
        Unweighted mean ``source_credibility`` of surviving news annotated
        signals — serves as the institutional-cover proxy.
    """
    # Engagement velocity from surviving social signals
    if social_ann:
        peak_eng = max(
            (max(a.signal.raw_engagement.values(), default=0.0) for a in social_ann),
            default=0.0,
        )
        velocity = peak_eng / (1.0 + peak_eng) if peak_eng > 0 else 0.0
    else:
        velocity = 0.0

    # Low-trust fraction from the raw social stream
    if social_raw:
        lt = sum(1 for s in social_raw if s.author_is_low_trust)
        lowtrust_fraction = lt / len(social_raw)
    else:
        lowtrust_fraction = 0.0

    # Institutional cover from surviving news
    if news_ann:
        news_cred = sum(a.signal.source_credibility for a in news_ann) / len(news_ann)
    else:
        news_cred = 0.5  # neutral prior when no news

    return HypeInputs(
        engagement_velocity=velocity,
        lowtrust_fraction=lowtrust_fraction,
        news_mean_credibility=news_cred,
    )


# ---------------------------------------------------------------------------
# Transcript pipeline
# ---------------------------------------------------------------------------

def _run_transcript_pipeline(
    transcripts: List[IngestedSignal],
    *,
    allow_llm: bool = True,
) -> Tuple[DeceptionScore, List[EvidenceAnchor]]:
    """Segment transcripts, compute DS, run Tier T2 escalation if needed.

    Returns (DeceptionScore, transcript_anchor_list).
    An empty list is returned when no transcripts are present.
    """
    if not transcripts:
        return _ZERO_DECEPTION, []

    full_text = "\n\n".join(t.body for t in transcripts if t.body.strip())
    if not full_text.strip():
        return _ZERO_DECEPTION, []

    try:
        transcript_obj = segment_transcript(full_text)
        deception = compute_deception_composite(transcript_obj)
    except Exception as exc:
        logger.warning("Transcript pipeline failed (%s) — returning zero deception.", exc)
        return _ZERO_DECEPTION, []

    # Tier T2 escalation: LLM confirms whether high-DS pairs are truly evasive
    if deception.ds >= DS_ESCALATION_THRESHOLD and transcript_obj.qa_pairs:
        try:
            verdicts = run_qa_evasion_check(transcript_obj.qa_pairs, allow_llm=allow_llm)
            confirmed = sum(1 for v in verdicts if v.is_evasive and not v.degraded)
            not_degraded = sum(1 for v in verdicts if not v.degraded)
            # If ALL non-degraded verdicts say "substantive" → ARD false positive
            if not_degraded > 0 and confirmed == 0:
                logger.info(
                    "Tier T2: all %d Q&A pairs confirmed substantive — "
                    "s_transcript overridden to 0.0",
                    not_degraded,
                )
                deception = DeceptionScore(
                    ds=deception.ds,
                    risk_level=deception.risk_level,
                    s_transcript=0.0,
                    axes_raw=deception.axes_raw,
                    axes_normalized=deception.axes_normalized,
                    qa_pair_count=deception.qa_pair_count,
                )
        except Exception as exc:
            logger.warning("Tier T2 evasion check failed (%s) — keeping DS score.", exc)

    # One anchor per transcript run: summarises the DS result
    anchors = [build_deception_anchor(transcripts[0], deception)]
    return deception, anchors


# ---------------------------------------------------------------------------
# SentimentNode
# ---------------------------------------------------------------------------


class SentimentNode:
    """LangGraph node that drives the full multi-modal sentiment pipeline.

    Stateless: all sub-components are module-level functions or lazy-loaded
    global objects.  Multiple concurrent invocations are safe.

    Usage (LangGraph)
    -----------------
    ::

        graph.add_node("sentiment_analysis", SentimentNode())

    The node reads from state:
        ``ticker``, ``lookback_days``, ``text_corpus_stream``, ``market_regime``

    The node writes to state:
        ``sentiment_analysis_report``  (``SentimentAlphaFactor.model_dump(mode="json")``)
    """

    def __call__(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """Invoke the sentiment pipeline.  Never raises — returns neutral on error."""
        try:
            return self._run(state)
        except Exception as exc:
            logger.error(
                "SentimentNode._run failed unexpectedly (%s) — emitting neutral factor.",
                exc,
                exc_info=True,
            )
            return {
                "sentiment_analysis_report": self._neutral_factor(state).model_dump(
                    mode="json"
                )
            }

    # ------------------------------------------------------------------ core

    def _run(self, state: Dict[str, Any]) -> Dict[str, Any]:
        ticker: str = str(state.get("ticker", "UNKNOWN")).upper()
        lookback_days: int = int(state.get("lookback_days", 7))
        raw_stream: List[IngestedSignal] = state.get("text_corpus_stream", [])
        market_regime = state.get("market_regime")
        allow_llm = bool(state.get("allow_llm", True))

        logger.info("SentimentNode: ticker=%s lookback=%dd signals=%d", ticker, lookback_days, len(raw_stream))

        # ── Regime weights ────────────────────────────────────────────────────
        rw: RegimeWeights = weights_from_state(market_regime)

        # ── Partition by modality ─────────────────────────────────────────────
        news_raw    = [s for s in raw_stream if _is_ct(s, ContentType.NEWS_SHORT)]
        social_raw  = [s for s in raw_stream if _is_ct(s, ContentType.SOCIAL_POST)]
        transcripts = [s for s in raw_stream if _is_ct(s, ContentType.CORPORATE_TRANSCRIPT)]

        # ── Tier 0 gate ───────────────────────────────────────────────────────
        news_t0,   n_dropped_news   = apply_tier0_gate(news_raw)
        social_t0, n_dropped_social = apply_tier0_gate(social_raw)
        logger.debug("Tier 0: news dropped=%d social dropped=%d", n_dropped_news, n_dropped_social)

        # ── Tier 1 FinBERT ────────────────────────────────────────────────────
        news_ann   = apply_tier1_finbert(news_t0,   modality="news")
        social_ann = apply_tier1_finbert(social_t0, modality="social")

        # ── Tier 2 LLM scoring ────────────────────────────────────────────────
        news_t2:   Tier2Result = run_tier2_scoring(news_ann, modality="news", ticker=ticker, allow_llm=allow_llm)
        social_t2: Tier2Result = run_tier2_scoring(social_ann, modality="social", ticker=ticker, allow_llm=allow_llm)

        # ── Transcript side-channel ───────────────────────────────────────────
        deception, transcript_anchors = _run_transcript_pipeline(transcripts, allow_llm=allow_llm)

        # ── Precision inputs per modality ─────────────────────────────────────
        news_cred = compute_mean_credibility(
            [a.signal.source_credibility for a in news_ann],
            [a.signal.salience for a in news_ann],
        )
        social_cred = compute_mean_credibility(
            [a.signal.source_credibility for a in social_ann],
            [a.signal.salience for a in social_ann],
        )
        transcript_cred = compute_mean_credibility(
            [s.source_credibility for s in transcripts],
            [s.salience for s in transcripts],
        )
        # Transcript confidence: lower when DS is high (evasion = uncertain direction)
        transcript_conf = max(0.0, 1.0 - deception.ds) if transcripts else 0.0

        modality_inputs: Dict[str, ModalityInput] = {
            "news": ModalityInput(
                score=news_t2.score,
                confidence=news_t2.confidence,
                sample_size=len(news_ann),
                mean_credibility=news_cred,
                weight=rw.omega_news,
            ),
            "social": ModalityInput(
                score=social_t2.score,
                confidence=social_t2.confidence,
                sample_size=len(social_ann),
                mean_credibility=social_cred,
                weight=rw.omega_social,
            ),
            "transcript": ModalityInput(
                score=deception.s_transcript,
                confidence=transcript_conf,
                sample_size=len(transcripts),
                mean_credibility=transcript_cred,
                weight=rw.omega_transcript,
            ),
        }

        # ── Precision-weighted fusion ─────────────────────────────────────────
        fusion = fuse(modality_inputs)

        # ── Contradiction + Hype Gate ─────────────────────────────────────────
        hype_inputs = _compute_hype_inputs(social_raw, social_ann, news_ann)
        contradiction = evaluate_contradiction(
            modality_scores={
                "news":       news_t2.score,
                "social":     social_t2.score,
                "transcript": deception.s_transcript,
            },
            precisions=fusion.precisions,
            raw_conviction=fusion.conviction,
            hype_inputs=hype_inputs,
            hype_handling=rw.hype_handling,
        )

        # ── Final composite values (post hype adjustment) ─────────────────────
        final_score      = contradiction.adjusted_score
        final_conviction = contradiction.conviction_penalized
        final_c          = contradiction.contradiction_index

        # ── Build narrative drivers ───────────────────────────────────────────
        news_drivers:   List[NarrativeDriver] = build_modality_narrative_drivers(
            news_ann, news_t2, news_t2.score, "news"
        )
        social_drivers: List[NarrativeDriver] = build_modality_narrative_drivers(
            social_ann, social_t2, social_t2.score, "social"
        )
        all_drivers: List[NarrativeDriver] = news_drivers + social_drivers

        all_anchors: List[EvidenceAnchor] = []
        for d in all_drivers:
            all_anchors.extend(d.anchors)
        all_anchors.extend(transcript_anchors)

        # ── Narrative synthesis ───────────────────────────────────────────────
        regime_ctx = RegimeContext(
            label=rw.label,  # type: ignore[arg-type]
            weight_vector=rw.as_dict,
            hype_handling=rw.hype_handling,
        )
        narrative = synthesize_narrative(
            ticker=ticker,
            composite_score=final_score,
            conviction=final_conviction,
            contradiction_index=final_c,
            deception_risk=deception.risk_level,
            deception_score=deception.ds,
            regime=regime_ctx,
            all_anchors=all_anchors,
            all_drivers=all_drivers,
            allow_llm=allow_llm,
        )

        # ── ModalityFactor records (audit) ────────────────────────────────────
        adj_tau = contradiction.adjusted_precisions
        modalities: Dict[str, ModalityFactor] = {
            m: ModalityFactor(
                score=contradiction.adjusted_scores.get(m, modality_inputs[m].score),
                confidence=modality_inputs[m].confidence,
                precision=adj_tau.get(m, fusion.precisions.get(m, 0.0)),
                weight_applied=modality_inputs[m].weight,
                sample_size=modality_inputs[m].sample_size,
            )
            for m in ("news", "social", "transcript")
        }

        # ── DeceptionBlock ────────────────────────────────────────────────────
        deception_block = DeceptionBlock(
            composite_score=deception.ds,
            risk_level=deception.risk_level,  # type: ignore[arg-type]
            axes=deception.axes_normalized,
            flagged_hedges=transcript_anchors,
        )

        # ── Assemble SentimentAlphaFactor ─────────────────────────────────────
        factor = SentimentAlphaFactor(
            ticker=ticker,
            evaluated_at=datetime.now(timezone.utc),
            lookback_days=lookback_days,
            composite_score=final_score,
            conviction=final_conviction,
            contradiction_index=final_c,
            modalities=modalities,
            deception=deception_block,
            regime=regime_ctx,
            narrative=narrative,
        )

        logger.info(
            "SentimentNode done: %s S=%.3f Conv=%.3f C=%.3f DS=%.3f hype=%s",
            ticker, final_score, final_conviction, final_c,
            deception.ds, contradiction.hype_fired,
        )
        return {"sentiment_analysis_report": factor.model_dump(mode="json")}

    # ------------------------------------------------------------------ fallback

    def _neutral_factor(self, state: Dict[str, Any]) -> SentimentAlphaFactor:
        """Build a zero-score SentimentAlphaFactor for the error / empty path."""
        ticker = str(state.get("ticker", "UNKNOWN")).upper()
        lookback_days = int(state.get("lookback_days", 7))
        rw = weights_from_state(state.get("market_regime"))

        regime_ctx = RegimeContext(
            label=rw.label,  # type: ignore[arg-type]
            weight_vector=rw.as_dict,
            hype_handling=rw.hype_handling,
        )
        return SentimentAlphaFactor(
            ticker=ticker,
            evaluated_at=datetime.now(timezone.utc),
            lookback_days=max(1, min(30, lookback_days)),
            composite_score=0.0,
            conviction=0.0,
            contradiction_index=0.0,
            modalities={
                m: ModalityFactor(
                    score=0.0, confidence=0.0, precision=0.0,
                    weight_applied=0.0, sample_size=0,
                )
                for m in ("news", "social", "transcript")
            },
            deception=DeceptionBlock(
                composite_score=0.0,
                risk_level="LOW",
                axes={k: 0.0 for k in DS_AXIS_WEIGHTS},
                flagged_hedges=[],
            ),
            regime=regime_ctx,
            narrative=synthesize_narrative(
                ticker=ticker,
                composite_score=0.0,
                conviction=0.0,
                contradiction_index=0.0,
                deception_risk="LOW",
                deception_score=0.0,
                regime=regime_ctx,
                all_anchors=[],
                all_drivers=[],
            ),
        )
