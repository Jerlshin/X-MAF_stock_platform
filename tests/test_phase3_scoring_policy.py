"""Phase 3 rank, factor-validity, reweighting, sentiment, and policy gates."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from investment_research.agents.fundamental.feature_builder import build_feature_row
from investment_research.agents.fundamental.score_engine import score_feature_rows
from investment_research.config.fundamental import DIMENSION_METRICS
from investment_research.data.fundamental.schemas import FundamentalSnapshot
from investment_research.orchestration.combiner.confidence import assign_confidence_label
from investment_research.orchestration.combiner.rules import combine_signals
from investment_research.orchestration.run_manifest import (
    CONFIDENCE_POLICY_VERSION,
    FUNDAMENTAL_SCORE_POLICY_VERSION,
    SCORE_POLICY_VERSION,
)


def _row(ticker: str, value: float, *, count: int = 0) -> dict:
    row = {
        "ticker": ticker,
        "market": "INDIA",
        "currency": "INR",
        "sector": "Information Technology",
        "industry": "IT Services",
        "as_of_date": "2026-08-13",
        "fiscal_period_end": "2026-03-31",
        "eligibility_status": "ELIGIBLE",
        "eligibility_reasons": [],
        "data_quality_score": 90.0,
        "source_freshness": {"annual_statement_age_days": 135},
        "metric_validity": {},
    }
    for metrics in DIMENSION_METRICS.values():
        for offset, metric in enumerate(metrics):
            row[metric] = value + offset * 0.001
    return row


def _by_ticker(rows: list[dict]) -> dict[str, dict]:
    return {row["ticker"]: row for row in rows}


def test_midrank_ties_are_equal_and_input_order_invariant() -> None:
    rows = [_row(f"REF{index:02d}.NS", float(index)) for index in range(13)]
    rows.extend([_row("TIE-A.NS", 20.0), _row("TIE-B.NS", 20.0)])

    first = _by_ticker(score_feature_rows(rows))
    second = _by_ticker(score_feature_rows(list(reversed(rows))))

    assert first["TIE-A.NS"]["metric_scores"] == first["TIE-B.NS"]["metric_scores"]
    assert first["TIE-A.NS"]["alpha_score"] == first["TIE-B.NS"]["alpha_score"]
    assert first["TIE-A.NS"]["metric_scores"] == second["TIE-A.NS"]["metric_scores"]


def test_clipping_requires_large_reference_and_preserves_raw_value() -> None:
    large = [_row(f"LARGE{index:02d}.NS", float(index)) for index in range(39)]
    large.append(_row("EXTREME.NS", 1_000_000.0))
    scored = _by_ticker(score_feature_rows(large))["EXTREME.NS"]

    assert scored["metric_clipping"]
    clipped = scored["metric_clipping"]["roe"]
    assert clipped["reference_count"] == 40
    assert clipped["raw_value"] == 1_000_000.0
    assert clipped["scoring_value"] < clipped["raw_value"]

    small = [_row(f"SMALL{index:02d}.NS", float(index)) for index in range(14)]
    small.append(_row("SMALL-EXTREME.NS", 1_000_000.0))
    assert _by_ticker(score_feature_rows(small))["SMALL-EXTREME.NS"]["metric_clipping"] == {}


def test_invalid_dimensions_are_disclosed_and_weights_reconcile_exactly() -> None:
    rows = [_row(f"REF{index:02d}.NS", float(index)) for index in range(15)]
    target = rows[0]
    for metric in DIMENSION_METRICS["safety"]:
        target[metric] = None

    scored = _by_ticker(score_feature_rows(rows))["REF00.NS"]

    assert "safety" in scored["suppressed_dimensions"]
    assert "revenue_acceleration" in scored["suppressed_metrics"]
    assert scored["dimension_scores"]["safety"] == 0.0
    assert sum(scored["dimension_weights"].values()) == 1.0
    assert sum(scored["dimension_contributions"].values()) == pytest.approx(
        scored["alpha_score"], abs=0.02
    )


def test_revenue_acceleration_orders_periods_and_rejects_small_base() -> None:
    snapshot = FundamentalSnapshot(
        ticker="TEST.NS",
        market="INDIA",
        currency="INR",
        sector="Information Technology",
        industry="IT Services",
        as_of_date="2026-08-13",
        fiscal_period_end="2026-03-31",
        raw_statements={},
        derived_metrics={
            "annual_revenue": {
                "2025-03-31": 1.0,
                "2024-03-31": 100.0,
                "2026-03-31": 120.0,
            },
        },
        missing_fields=[],
        eligibility_status="ELIGIBLE",
        eligibility_reasons=[],
        source_freshness={},
    )

    row = build_feature_row(snapshot)

    assert row["annual_revenue_values"] == [120.0, 1.0, 100.0]
    assert row["revenue_acceleration"] is None
    validity = row["metric_validity"]["revenue_acceleration"]
    assert validity["valid"] is False
    assert validity["scoring_eligible"] is False
    assert "base is too small" in validity["reason"]
    assert row["metric_units"]["revenue_acceleration"] == "percentage_points"


def _fundamental() -> SimpleNamespace:
    return SimpleNamespace(
        ticker="TEST.NS",
        alpha_score=50.0,
        confidence="medium",
        red_flags=[],
        data_quality_score=90.0,
        peer_quality="sector_robust",
        peer_group_type="sector",
        peer_group_label="Information Technology",
        peer_count=20,
        annual_statement_age_days=100,
    )


def _sentiment(score: float) -> dict:
    return {
        "composite_score": score,
        "conviction": 1.0,
        "modalities": {"news": {"score": score, "confidence": 1.0, "sample_size": 5}},
        "deception": {"risk_level": "LOW"},
    }


def _sentiment_points(score: float) -> float:
    decision = combine_signals(
        _fundamental(),
        _sentiment(score),
        None,
        investment_horizon="long_term",
    )
    return next(
        item.points
        for item in decision.score_contributions
        if item.key == "sentiment_adjustment"
    )


def test_long_term_sentiment_is_continuous_bounded_and_zero_at_neutral() -> None:
    inputs = [-1.0, -0.36, -0.35, -0.34, 0.0, 0.34, 0.35, 0.36, 1.0]
    points = [_sentiment_points(value) for value in inputs]

    assert points == sorted(points)
    assert points[4] == 0.0
    assert points[2] - points[1] == pytest.approx(0.03)
    assert points[3] - points[2] == pytest.approx(0.03)
    assert max(abs(value) for value in points) == 3.0


def test_evidence_thresholds_and_policy_versions_are_promoted() -> None:
    assert assign_confidence_label(0.7999, 0.90) != "high"
    assert assign_confidence_label(0.80, 0.60) == "high"
    assert assign_confidence_label(0.90, 0.80) == "very high"
    assert FUNDAMENTAL_SCORE_POLICY_VERSION == "fundamental-rank-v3"
    assert SCORE_POLICY_VERSION == "combiner-v3"
    assert CONFIDENCE_POLICY_VERSION == "confidence-v2"
