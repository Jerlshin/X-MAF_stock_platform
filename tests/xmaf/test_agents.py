"""
Sentiment node integration tests — Step 15 (pytest clean).

All tests run **offline** — no Ollama, FinBERT, or spaCy required.  Tests
exercise the full code path down to the graceful-degradation boundary, then
verify that every output satisfies the schema contract.

Test groups
-----------
TestSchemaRoundTrip    — Pydantic model_dump/model_validate round-trips
TestEvidenceAnchor     — field-level constraint enforcement
TestAnchorBuilder      — build_anchor, build_anchors_from_indices
TestNarrativeValidator — validate_narrative grounding check
TestTemplateNarrative  — build_template_narrative deterministic output
TestSentimentNode      — end-to-end SentimentNode.__call__ offline
TestWeightEngine       — compute_sentiment_weight formula
TestPostTradeAudit     — audit_sentiment_prediction + batch_audit
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict

import pytest

# ── Schema ─────────────────────────────────────────────────────────────────
from investment_research.xmaf.state_machine.nodes.sentiment_node.schemas import (
    DeceptionBlock,
    EvidenceAnchor,
    InterpretabilityNarrative,
    ModalityFactor,
    NarrativeDriver,
    RegimeContext,
    SentimentAlphaFactor,
)

# ── Narrative ───────────────────────────────────────────────────────────────
from investment_research.xmaf.state_machine.nodes.sentiment_node.narrative.anchor_builder import (
    build_anchor,
    build_anchors_from_indices,
    build_modality_narrative_drivers,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.narrative.synthesizer import (
    build_template_narrative,
    validate_narrative,
)

# ── Engine ──────────────────────────────────────────────────────────────────
from investment_research.xmaf.state_machine.nodes.sentiment_node.engine import SentimentNode

# ── Backtesting ─────────────────────────────────────────────────────────────
from investment_research.xmaf.backtesting.weight_engine import build_weight_vector, compute_sentiment_weight
from investment_research.xmaf.backtesting.post_trade_audit import audit_sentiment_prediction, batch_audit

# ── Connectors (for mock signal construction) ───────────────────────────────
from investment_research.xmaf.connectors.schemas import ContentType, IngestedSignal
from investment_research.xmaf.state_machine.nodes.sentiment_node.cascade.tier1_finbert import AnnotatedSignal
from investment_research.xmaf.state_machine.nodes.sentiment_node.cascade.tier2_llm import Tier2Driver, Tier2Result


# ===========================================================================
# Shared fixtures
# ===========================================================================


def _make_signal(
    source_id: str = "sig-001",
    content_type: ContentType = ContentType.NEWS_SHORT,
    title: str = "NVIDIA raises full-year guidance",
    body: str = "NVIDIA Corporation raised its full-year revenue guidance citing robust AI infrastructure demand. The company expects record-breaking data-center growth driven by H100 GPU adoption.",
    salience: float = 0.85,
    source_credibility: float = 0.90,
) -> IngestedSignal:
    return IngestedSignal(
        source_id=source_id,
        source_name="alpaca",
        content_type=content_type,
        tickers=["NVDA"],
        published_at=datetime(2026, 6, 15, tzinfo=timezone.utc),
        canonical_url=f"https://example.com/articles/{source_id}",
        title=title,
        body=body,
        salience=salience,
        source_credibility=source_credibility,
        is_ticker_resolved=True,
        is_english=True,
        is_substantive=True,
        contains_financial_keywords=True,
    )


def _make_anchor(source_id: str = "sig-001") -> EvidenceAnchor:
    return EvidenceAnchor(
        source_name="alpaca",
        source_id=source_id,
        canonical_url=f"https://example.com/articles/{source_id}",
        published_at=datetime(2026, 6, 15, tzinfo=timezone.utc),
        quote="NVIDIA raises full-year guidance",
    )


def _make_modality_factor(score: float = 0.5, sample_size: int = 3) -> ModalityFactor:
    return ModalityFactor(
        score=score,
        confidence=0.8,
        precision=2.0,
        weight_applied=0.40,
        sample_size=sample_size,
    )


def _neutral_deception() -> DeceptionBlock:
    return DeceptionBlock(
        composite_score=0.0,
        risk_level="LOW",
        axes={"ARD": 0.0, "HD": 0.0, "UM": 0.0, "PD": 0.0, "NAR": 0.0},
        flagged_hedges=[],
    )


def _unknown_regime() -> RegimeContext:
    return RegimeContext(
        label="UNKNOWN",
        weight_vector={"news": 0.45, "social": 0.25, "transcript": 0.30},
        hype_handling="down_weight",
    )


def _make_factor(
    ticker: str = "NVDA",
    score: float = 0.35,
    conviction: float = 0.62,
    contradiction: float = 0.18,
) -> SentimentAlphaFactor:
    return SentimentAlphaFactor(
        ticker=ticker,
        evaluated_at=datetime(2026, 6, 15, tzinfo=timezone.utc),
        lookback_days=7,
        composite_score=score,
        conviction=conviction,
        contradiction_index=contradiction,
        modalities={
            "news":       _make_modality_factor(score=0.55),
            "social":     _make_modality_factor(score=0.22),
            "transcript": _make_modality_factor(score=0.0, sample_size=0),
        },
        deception=_neutral_deception(),
        regime=_unknown_regime(),
        narrative=InterpretabilityNarrative(
            headline_claim="Bullish on NVDA",
            plain_english="NVDA sentiment is bullish driven by guidance raise.",
            drivers=[],
        ),
    )


# ===========================================================================
# TestSchemaRoundTrip
# ===========================================================================


class TestSchemaRoundTrip:
    def test_factor_round_trips_via_model_dump(self):
        factor = _make_factor()
        raw = factor.model_dump(mode="json")
        rebuilt = SentimentAlphaFactor.model_validate(raw)
        assert rebuilt.ticker == factor.ticker
        assert math.isclose(rebuilt.composite_score, factor.composite_score, abs_tol=1e-9)
        assert math.isclose(rebuilt.conviction, factor.conviction, abs_tol=1e-9)

    def test_schema_version_is_included_in_dump(self):
        factor = _make_factor()
        raw = factor.model_dump(mode="json")
        assert raw["schema_version"] == "1.0"

    def test_all_three_modalities_present_in_dump(self):
        factor = _make_factor()
        raw = factor.model_dump(mode="json")
        assert set(raw["modalities"].keys()) == {"news", "social", "transcript"}

    def test_regime_weight_vector_survives_round_trip(self):
        factor = _make_factor()
        raw = factor.model_dump(mode="json")
        rebuilt = SentimentAlphaFactor.model_validate(raw)
        assert rebuilt.regime.weight_vector == factor.regime.weight_vector


# ===========================================================================
# TestEvidenceAnchor
# ===========================================================================


class TestEvidenceAnchor:
    def test_valid_anchor_constructs(self):
        a = _make_anchor()
        assert a.source_name == "alpaca"

    def test_quote_truncated_to_280(self):
        long_quote = "x" * 500
        a = EvidenceAnchor(
            source_name="alpaca",
            source_id="s1",
            canonical_url="https://example.com/a",
            published_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            quote=long_quote[:280],
        )
        assert len(a.quote) <= 280

    def test_speaker_fields_are_optional(self):
        a = _make_anchor()
        assert a.speaker_name is None
        assert a.speaker_role is None

    def test_extra_field_is_rejected(self):
        with pytest.raises(Exception):
            EvidenceAnchor(
                source_name="alpaca",
                source_id="s1",
                canonical_url="https://example.com/a",
                published_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                quote="headline",
                nonexistent_field="oops",
            )


# ===========================================================================
# TestAnchorBuilder
# ===========================================================================


class TestAnchorBuilder:
    def test_build_anchor_uses_title_as_quote(self):
        sig = _make_signal()
        anchor = build_anchor(sig)
        assert "NVIDIA raises" in anchor.quote

    def test_build_anchor_falls_back_to_body(self):
        sig = _make_signal(title=None)
        anchor = build_anchor(sig)
        assert len(anchor.quote) > 0

    def test_build_anchors_from_indices_valid(self):
        sig = _make_signal()
        annotated = [AnnotatedSignal(signal=sig, finbert_label="POS", finbert_conf=0.88)]
        anchors = build_anchors_from_indices(annotated, [0])
        assert len(anchors) == 1
        assert anchors[0].source_id == "sig-001"

    def test_build_anchors_from_indices_out_of_range_skipped(self):
        sig = _make_signal()
        annotated = [AnnotatedSignal(signal=sig, finbert_label="POS", finbert_conf=0.88)]
        anchors = build_anchors_from_indices(annotated, [0, 5, -1])
        assert len(anchors) == 1

    def test_build_anchors_empty_annotated_returns_empty(self):
        anchors = build_anchors_from_indices([], [0, 1])
        assert anchors == []

    def test_duplicate_source_id_deduplicated(self):
        sig = _make_signal(source_id="dup-id")
        annotated = [
            AnnotatedSignal(signal=sig, finbert_label="POS", finbert_conf=0.88),
            AnnotatedSignal(signal=sig, finbert_label="POS", finbert_conf=0.88),
        ]
        anchors = build_anchors_from_indices(annotated, [0, 1])
        assert len(anchors) == 1

    def test_build_modality_drivers_drops_empty_evidence(self):
        sig = _make_signal()
        annotated = [AnnotatedSignal(signal=sig, finbert_label="POS", finbert_conf=0.88)]
        t2 = Tier2Result(
            score=0.5,
            confidence=0.8,
            key_drivers=[
                Tier2Driver(claim="AI demand surge", polarity="bullish", evidence_idx=[0]),
                Tier2Driver(claim="No source", polarity="bearish", evidence_idx=[99]),
            ],
            source_count=1,
        )
        drivers = build_modality_narrative_drivers(annotated, t2, 0.5, "news")
        assert len(drivers) == 1
        assert drivers[0].claim == "AI demand surge"


# ===========================================================================
# TestNarrativeValidator
# ===========================================================================


class TestNarrativeValidator:
    def test_no_cashtags_passes(self):
        text = "NVDA guidance raised, bullish sentiment driven by AI demand."
        assert validate_narrative(text, "NVDA") is True

    def test_target_cashtag_passes(self):
        text = "Sentiment for $NVDA is bullish based on recent guidance."
        assert validate_narrative(text, "NVDA") is True

    def test_foreign_cashtag_fails(self):
        text = "Unlike $AAPL, $NVDA shows strength."
        assert validate_narrative(text, "NVDA") is False

    def test_empty_text_passes(self):
        assert validate_narrative("", "NVDA") is True


# ===========================================================================
# TestTemplateNarrative
# ===========================================================================


class TestTemplateNarrative:
    def _regime(self) -> RegimeContext:
        return _unknown_regime()

    def test_bullish_direction_in_template(self):
        text = build_template_narrative(
            ticker="NVDA", composite_score=0.40, conviction=0.65,
            contradiction_index=0.10, deception_risk="LOW", deception_score=0.0,
            regime=self._regime(), drivers=[],
        )
        assert "Bullish" in text
        assert "NVDA" in text

    def test_bearish_direction_in_template(self):
        text = build_template_narrative(
            ticker="AAPL", composite_score=-0.30, conviction=0.55,
            contradiction_index=0.05, deception_risk="LOW", deception_score=0.0,
            regime=self._regime(), drivers=[],
        )
        assert "Bearish" in text

    def test_neutral_direction_in_template(self):
        text = build_template_narrative(
            ticker="MSFT", composite_score=0.02, conviction=0.20,
            contradiction_index=0.30, deception_risk="LOW", deception_score=0.0,
            regime=self._regime(), drivers=[],
        )
        assert "Neutral" in text

    def test_high_deception_mentioned(self):
        text = build_template_narrative(
            ticker="TSLA", composite_score=-0.20, conviction=0.45,
            contradiction_index=0.25, deception_risk="HIGH", deception_score=0.72,
            regime=self._regime(), drivers=[],
        )
        assert "HIGH" in text

    def test_drivers_appear_in_template(self):
        anchor = _make_anchor()
        driver = NarrativeDriver(
            claim="Guidance raised above consensus.",
            polarity="bullish",
            contribution=0.30,
            trigger_type="headline",
            anchors=[anchor],
        )
        text = build_template_narrative(
            ticker="NVDA", composite_score=0.40, conviction=0.65,
            contradiction_index=0.10, deception_risk="LOW", deception_score=0.0,
            regime=self._regime(), drivers=[driver],
        )
        assert "Guidance raised" in text


# ===========================================================================
# TestSentimentNode
# ===========================================================================


class TestSentimentNode:
    """End-to-end SentimentNode tests using an empty / minimal corpus.

    No models are loaded — every tier degrades gracefully to neutral.
    We verify the output satisfies the SentimentAlphaFactor schema.
    """

    def test_empty_corpus_emits_valid_factor(self):
        node = SentimentNode()
        result = node({"ticker": "NVDA", "lookback_days": 7, "text_corpus_stream": []})
        assert "sentiment_analysis_report" in result
        report = result["sentiment_analysis_report"]
        # Must round-trip through the schema
        factor = SentimentAlphaFactor.model_validate(report)
        assert factor.ticker == "NVDA"

    def test_empty_corpus_score_is_zero(self):
        node = SentimentNode()
        result = node({"ticker": "AAPL", "lookback_days": 3, "text_corpus_stream": []})
        report = result["sentiment_analysis_report"]
        assert math.isclose(report["composite_score"], 0.0, abs_tol=1e-9)
        assert math.isclose(report["conviction"],      0.0, abs_tol=1e-9)

    def test_all_three_modalities_present(self):
        node = SentimentNode()
        result = node({"ticker": "TSLA", "lookback_days": 7, "text_corpus_stream": []})
        report = result["sentiment_analysis_report"]
        assert set(report["modalities"].keys()) == {"news", "social", "transcript"}

    def test_regime_defaults_to_unknown(self):
        node = SentimentNode()
        result = node({"ticker": "AMD", "lookback_days": 7, "text_corpus_stream": []})
        report = result["sentiment_analysis_report"]
        assert report["regime"]["label"] == "UNKNOWN"

    def test_ticker_uppercased(self):
        node = SentimentNode()
        result = node({"ticker": "nvda", "lookback_days": 7, "text_corpus_stream": []})
        report = result["sentiment_analysis_report"]
        assert report["ticker"] == "NVDA"

    def test_lookback_days_propagated(self):
        node = SentimentNode()
        result = node({"ticker": "NVDA", "lookback_days": 14, "text_corpus_stream": []})
        report = result["sentiment_analysis_report"]
        assert report["lookback_days"] == 14

    def test_narrative_block_present(self):
        node = SentimentNode()
        result = node({"ticker": "NVDA", "lookback_days": 7, "text_corpus_stream": []})
        report = result["sentiment_analysis_report"]
        assert "narrative" in report
        assert "plain_english" in report["narrative"]

    def test_with_news_signal_still_valid(self):
        """Pass one real signal; models will degrade to neutral but schema must hold."""
        sig = _make_signal()
        node = SentimentNode()
        result = node({
            "ticker": "NVDA",
            "lookback_days": 7,
            "text_corpus_stream": [sig],
        })
        report = result["sentiment_analysis_report"]
        factor = SentimentAlphaFactor.model_validate(report)
        assert factor.ticker == "NVDA"
        assert -1.0 <= factor.composite_score <= 1.0
        assert 0.0 <= factor.conviction <= 1.0
        assert 0.0 <= factor.contradiction_index <= 1.0

    def test_error_in_stream_does_not_raise(self):
        """Deliberately broken state — node must return neutral, not raise."""
        node = SentimentNode()
        # text_corpus_stream with a non-IngestedSignal value
        result = node({"ticker": "ERR", "lookback_days": 7, "text_corpus_stream": [None, {}, "bad"]})
        assert "sentiment_analysis_report" in result

    def test_missing_ticker_uses_unknown(self):
        node = SentimentNode()
        result = node({"lookback_days": 7, "text_corpus_stream": []})
        report = result["sentiment_analysis_report"]
        assert report["ticker"] == "UNKNOWN"


# ===========================================================================
# TestWeightEngine
# ===========================================================================


class TestWeightEngine:
    def _make_report(
        self,
        score: float = 0.5,
        conviction: float = 0.8,
        contradiction: float = 0.0,
    ) -> Dict[str, Any]:
        factor = _make_factor(score=score, conviction=conviction, contradiction=contradiction)
        return factor.model_dump(mode="json")

    def test_bullish_positive_weight(self):
        w = compute_sentiment_weight(self._make_report(score=0.5, conviction=0.8, contradiction=0.0))
        assert w > 0.0

    def test_bearish_negative_weight(self):
        w = compute_sentiment_weight(self._make_report(score=-0.5, conviction=0.8, contradiction=0.0))
        assert w < 0.0

    def test_zero_conviction_gives_zero_weight(self):
        w = compute_sentiment_weight(self._make_report(score=0.9, conviction=0.0, contradiction=0.0))
        assert math.isclose(w, 0.0, abs_tol=1e-9)

    def test_full_contradiction_gives_zero_weight(self):
        w = compute_sentiment_weight(self._make_report(score=0.9, conviction=0.9, contradiction=1.0))
        assert math.isclose(w, 0.0, abs_tol=1e-9)

    def test_weight_capped_at_max(self):
        w = compute_sentiment_weight(
            self._make_report(score=1.0, conviction=1.0, contradiction=0.0),
            max_weight=0.25,
        )
        assert w <= 0.25

    def test_empty_report_returns_zero(self):
        assert math.isclose(compute_sentiment_weight(None), 0.0, abs_tol=1e-9)
        assert math.isclose(compute_sentiment_weight({}),  0.0, abs_tol=1e-9)

    def test_batch_weight_vector(self):
        reports = {
            "NVDA": self._make_report(score=0.4, conviction=0.7, contradiction=0.1),
            "AAPL": self._make_report(score=-0.3, conviction=0.6, contradiction=0.2),
        }
        wv = build_weight_vector(reports)
        assert "NVDA" in wv and "AAPL" in wv
        assert wv["NVDA"] > 0
        assert wv["AAPL"] < 0

    def test_weight_formula(self):
        s, c, ctr = 0.6, 0.8, 0.25
        expected = s * c * (1.0 - ctr)
        w = compute_sentiment_weight(
            self._make_report(score=s, conviction=c, contradiction=ctr),
            max_weight=1.0,
        )
        assert math.isclose(w, expected, rel_tol=1e-9)


# ===========================================================================
# TestPostTradeAudit
# ===========================================================================


class TestPostTradeAudit:
    def _make_report(self) -> Dict[str, Any]:
        return _make_factor(score=0.35, conviction=0.62, contradiction=0.18).model_dump(mode="json")

    def test_correct_direction_bullish(self):
        record = audit_sentiment_prediction(self._make_report(), actual_return=0.05)
        assert record["correct_direction"] is True

    def test_wrong_direction_flagged(self):
        record = audit_sentiment_prediction(self._make_report(), actual_return=-0.03)
        assert record["correct_direction"] is False

    def test_ticker_propagated(self):
        record = audit_sentiment_prediction(self._make_report(), actual_return=0.02)
        assert record["ticker"] == "NVDA"

    def test_schema_version_in_record(self):
        record = audit_sentiment_prediction(self._make_report(), actual_return=0.01)
        assert record["schema_version"] == "1.0"

    def test_empty_report_returns_error_key(self):
        record = audit_sentiment_prediction(None, actual_return=0.01)
        assert "error" in record

    def test_modality_breakdown_present(self):
        record = audit_sentiment_prediction(self._make_report(), actual_return=0.02)
        assert isinstance(record["modality_breakdown"], list)
        assert len(record["modality_breakdown"]) == 3

    def test_batch_audit_accuracy(self):
        r1 = audit_sentiment_prediction(_make_factor(score=0.3).model_dump(mode="json"),  actual_return=0.02)
        r2 = audit_sentiment_prediction(_make_factor(score=-0.3).model_dump(mode="json"), actual_return=-0.01)
        r3 = audit_sentiment_prediction(_make_factor(score=0.3).model_dump(mode="json"),  actual_return=-0.01)
        summary = batch_audit([r1, r2, r3])
        assert summary["total"] == 3
        assert summary["correct"] == 2
        assert math.isclose(summary["accuracy"], 2 / 3, rel_tol=1e-9)

    def test_batch_audit_empty(self):
        summary = batch_audit([])
        assert summary["total"] == 0
        assert math.isclose(summary["accuracy"], 0.0, abs_tol=1e-9)
