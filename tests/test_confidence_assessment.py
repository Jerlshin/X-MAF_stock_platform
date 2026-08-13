import unittest

from investment_research.data.fundamental.schemas import FundamentalAgentOutput
from investment_research.orchestration.combiner.confidence import (
    assess_confidence,
    assign_confidence_label,
)
from investment_research.orchestration.regime.schemas import RegimeNodeOutput


def fundamental_fixture() -> FundamentalAgentOutput:
    return FundamentalAgentOutput(
        ticker="RELIANCE.NS",
        market="INDIA",
        currency="INR",
        as_of_date="2026-07-24",
        fiscal_period_end="2026-03-31",
        eligibility_status="ELIGIBLE",
        data_quality_score=65.0,
        timestamp="2026-07-24T00:00:00Z",
        alpha_score=49.0,
        raw_quality_score=6.0,
        raw_growth_score=5.0,
        raw_safety_score=6.0,
        raw_valuation_score=5.0,
        top_drivers=[],
        red_flags=[],
        key_metrics={},
        confidence="medium",
        peer_group_type="market",
        peer_group_label="INDIA",
        peer_count=10,
        peer_quality="market_fallback",
        annual_statement_age_days=116,
    )


def sentiment_fixture() -> dict:
    return {
        "composite_score": 0.85,
        "modalities": {
            "news": {"sample_size": 25},
            "social": {"sample_size": 0},
            "transcript": {"sample_size": 0},
        },
    }


def regime_fixture(coverage: float) -> RegimeNodeOutput:
    return RegimeNodeOutput(
        equity_trend_regime="SIDEWAYS",
        volatility_regime="HIGH_VOL",
        rate_regime="UNKNOWN" if coverage < 1.0 else "NEUTRAL",
        macro_growth_regime="UNKNOWN" if coverage < 1.0 else "SLOWDOWN",
        overall_regime="MIXED",
        subregime_coverage=coverage,
        drivers=[],
        features_used={},
        diagnostics=[],
    )


class ConfidenceAssessmentTests(unittest.TestCase):
    def test_stricter_v2_policy_keeps_thin_fixture_low_when_macro_is_complete(self):
        observed = assess_confidence(
            fundamental_fixture(),
            sentiment_fixture(),
            regime_fixture(0.5),
            None,
            {"model_available": False, "model_status": "stale_model_panel"},
        )
        macro_complete = assess_confidence(
            fundamental_fixture(),
            sentiment_fixture(),
            regime_fixture(1.0),
            None,
            {"model_available": False, "model_status": "stale_model_panel"},
        )

        self.assertAlmostEqual(observed.evidence_sufficiency, 0.6616, places=3)
        self.assertEqual(observed.label, "low")
        self.assertAlmostEqual(macro_complete.evidence_sufficiency, 0.7116, places=3)
        self.assertEqual(macro_complete.label, "low")
        self.assertEqual(observed.n_signals, 3)

    def test_component_contributions_reconcile_exactly(self):
        assessment = assess_confidence(
            fundamental_fixture(),
            sentiment_fixture(),
            regime_fixture(0.5),
            None,
        )
        self.assertAlmostEqual(
            sum(component.contribution for component in assessment.components),
            assessment.evidence_sufficiency,
            places=12,
        )

    def test_lookup_boundaries_match_published_table(self):
        fixtures = {
            (0.90, 0.20): "low",
            (0.90, 0.50): "moderate",
            (0.90, 0.70): "high",
            (0.90, 0.90): "very high",
            (0.75, 0.20): "very low",
            (0.75, 0.50): "low",
            (0.75, 0.70): "moderate",
            (0.60, 0.20): "very low",
            (0.60, 0.50): "low",
            (0.60, 0.70): "moderate",
            (0.40, 0.50): "very low",
            (0.40, 0.70): "low",
        }
        for (evidence, agreement), expected in fixtures.items():
            with self.subTest(evidence=evidence, agreement=agreement):
                self.assertEqual(
                    assign_confidence_label(evidence, agreement),
                    expected,
                )


if __name__ == "__main__":
    unittest.main()
