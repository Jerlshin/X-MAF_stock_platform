import unittest

from investment_research.orchestration.combiner.rules import aggregate_sentiment_score, combine_signals
from investment_research.orchestration.regime.schemas import RegimeNodeOutput
from investment_research.data.fundamental.schemas import FundamentalAgentOutput


def make_fundamental(ticker="AAPL", alpha_score=56.0, confidence="medium", red_flags=None):
    return FundamentalAgentOutput(
        ticker=ticker,
        market="US",
        currency="USD",
        as_of_date="2026-06-18",
        fiscal_period_end="2025-12-31",
        eligibility_status="ELIGIBLE",
        data_quality_score=95.0,
        timestamp="2026-06-18T00:00:00",
        alpha_score=alpha_score,
        raw_quality_score=20.0,
        raw_growth_score=20.0,
        raw_safety_score=20.0,
        raw_valuation_score=20.0,
        top_drivers=[("Quality", 20.0)],
        red_flags=red_flags or [],
        key_metrics={},
        confidence=confidence,
        peer_group_type="sector",
        peer_group_label="Technology",
        peer_count=8,
        annual_statement_age_days=100,
    )


def make_sentiment(news=None, social=None, transcript=None, deception="LOW"):
    values = {"news": news, "social": social, "transcript": transcript}
    weights = {"news": 0.50, "social": 0.20, "transcript": 0.30}
    weighted = [
        (metric[0] * metric[1] * weights[name], metric[1] * weights[name])
        for name, metric in values.items()
        if metric is not None
    ]
    denominator = sum(weight for _score, weight in weighted)
    composite = sum(score for score, _weight in weighted) / denominator if denominator else 0.0
    conviction = denominator / sum(weights[name] for name, metric in values.items() if metric is not None)
    return {
        "ticker": "AAPL",
        "composite_score": composite,
        "conviction": conviction,
        "contradiction_index": 0.0,
        "modalities": {
            name: {
                "score": metric[0],
                "confidence": metric[1],
                "precision": metric[1] * weights[name],
                "weight_applied": weights[name],
                "sample_size": 1,
            }
            for name, metric in values.items()
            if metric is not None
        },
        "deception": {"risk_level": deception, "composite_score": 0.0},
        "narrative": {
            "headline_claim": "Fixture sentiment",
            "plain_english": "fixture sentiment",
            "drivers": [{"claim": "fixture sentiment"}],
        },
        "schema_version": "1.0",
    }


def make_regime(overall="RISK_ON", volatility="NORMAL_VOL", rates="NEUTRAL", macro="EXPANSION"):
    return RegimeNodeOutput(
        equity_trend_regime="BULL",
        volatility_regime=volatility,
        rate_regime=rates,
        macro_growth_regime=macro,
        overall_regime=overall,
        confidence=1.0,
        drivers=[],
        features_used={},
        diagnostics=[],
    )


class CombinerRulesTests(unittest.TestCase):
    def test_positive_sentiment_and_risk_on_lift_score_and_confidence(self):
        decision = combine_signals(
            make_fundamental(alpha_score=66.0, confidence="medium"),
            make_sentiment(news=(0.8, 0.9), social=(0.5, 0.8)),
            make_regime(overall="RISK_ON", volatility="LOW_VOL", macro="EXPANSION"),
        )

        self.assertEqual(decision.base_label, "STRONG BUY")
        self.assertEqual(decision.final_label, "STRONG BUY")
        self.assertGreater(decision.combined_score, 66.0)
        self.assertEqual(decision.adjusted_confidence, "medium")
        self.assertGreater(decision.confidence_assessment.evidence_sufficiency, 0.70)
        self.assertGreater(decision.confidence_assessment.signal_agreement, 0.60)
        self.assertTrue(any("Positive aggregate sentiment" in item for item in decision.modifiers))

    def test_risk_off_demotes_marginal_buy_to_watchlist(self):
        decision = combine_signals(
            make_fundamental(alpha_score=55.0, confidence="high"),
            None,
            make_regime(overall="RISK_OFF", volatility="HIGH_VOL", macro="SLOWDOWN"),
        )

        self.assertEqual(decision.base_label, "BUY")
        self.assertEqual(decision.final_label, "WATCHLIST")
        self.assertTrue(any("watchlist" in warning.lower() for warning in decision.risk_warnings))

    def test_long_term_plan_does_not_collapse_confidence_on_high_vol_alone(self):
        decision = combine_signals(
            make_fundamental(alpha_score=72.0, confidence="high"),
            None,
            make_regime(overall="RISK_OFF", volatility="HIGH_VOL", macro="EXPANSION"),
            investment_horizon="long_term",
        )

        self.assertEqual(decision.investment_horizon, "long_term")
        self.assertEqual(decision.adjusted_confidence, "low")
        self.assertGreater(decision.confidence_assessment.evidence_sufficiency, 0.70)
        self.assertLess(decision.confidence_assessment.signal_agreement, 0.35)
        self.assertGreaterEqual(decision.combined_score, 65.0)
        self.assertTrue(any("Long-term horizon" in item for item in decision.modifiers))
        self.assertTrue(any("less decisive for a long-term plan" in item for item in decision.risk_warnings))

    def test_intraday_plan_penalizes_risk_off_high_vol_more_strongly(self):
        decision = combine_signals(
            make_fundamental(alpha_score=72.0, confidence="high"),
            None,
            make_regime(overall="RISK_OFF", volatility="HIGH_VOL", macro="EXPANSION"),
            investment_horizon="intraday",
        )

        self.assertEqual(decision.investment_horizon, "intraday")
        self.assertEqual(decision.adjusted_confidence, "low")
        self.assertLess(decision.combined_score, 60.0)
        self.assertTrue(any("real-time price action" in item for item in decision.risk_warnings))

    def test_negative_transcript_and_high_deception_reduce_conviction(self):
        decision = combine_signals(
            make_fundamental(alpha_score=72.0, confidence="high"),
            make_sentiment(news=(0.1, 0.8), transcript=(-0.6, 0.9), deception="HIGH"),
            make_regime(overall="RISK_ON", volatility="NORMAL_VOL", macro="EXPANSION"),
        )

        without_sentiment = combine_signals(
            make_fundamental(alpha_score=72.0, confidence="high"),
            None,
            make_regime(overall="RISK_ON", volatility="NORMAL_VOL", macro="EXPANSION"),
        )
        self.assertLess(decision.combined_score, without_sentiment.combined_score)
        self.assertEqual(decision.adjusted_confidence, "low")
        self.assertTrue(any("Transcript sentiment is negative" in warning for warning in decision.risk_warnings))
        self.assertTrue(any("Executive deception risk is HIGH" in warning for warning in decision.risk_warnings))

    def test_contraction_and_tightening_add_risk_warnings(self):
        decision = combine_signals(
            make_fundamental(alpha_score=68.0, confidence="high"),
            None,
            make_regime(overall="RISK_OFF", volatility="HIGH_VOL", rates="TIGHTENING", macro="CONTRACTION"),
        )

        self.assertLess(decision.combined_score, 68.0)
        self.assertTrue(any("Tightening rates" in warning for warning in decision.risk_warnings))
        self.assertTrue(any("contractionary" in warning for warning in decision.risk_warnings))

    def test_missing_sentiment_and_regime_are_safe(self):
        decision = combine_signals(make_fundamental(alpha_score=45.0), None, None)

        self.assertEqual(decision.base_label, "HOLD")
        self.assertEqual(decision.final_label, "HOLD")
        self.assertIn("combiner: sentiment unavailable", decision.diagnostics)
        self.assertIn("combiner: regime unavailable or unknown", decision.diagnostics)

    def test_aggregate_sentiment_weights_available_segments(self):
        score = aggregate_sentiment_score(make_sentiment(news=(0.5, 1.0), transcript=(-0.5, 1.0)))

        self.assertAlmostEqual(score, 0.125)

    def test_low_conviction_sentiment_has_bounded_score_impact(self):
        sentiment = make_sentiment(news=(0.9, 0.9))
        sentiment["conviction"] = 0.10

        decision = combine_signals(
            make_fundamental(alpha_score=60.0, confidence="high"),
            sentiment,
            make_regime(overall="MIXED", volatility="NORMAL_VOL", macro="EXPANSION"),
        )

        self.assertLess(decision.combined_score - 61.0, 1.0)
        self.assertAlmostEqual(decision.sentiment_conviction, 0.10)
        self.assertTrue(any("below 0.25" in item for item in decision.risk_warnings))

    def test_runtime_evidence_policy_downgrades_deterministic_thin_run(self):
        fundamental = make_fundamental(alpha_score=70.0, confidence="high")
        fundamental.peer_group_type = "market"
        fundamental.peer_group_label = "INDIA"
        fundamental.peer_count = 4
        fundamental.annual_statement_age_days = 480

        decision = combine_signals(
            fundamental,
            None,
            make_regime(overall="MIXED", volatility="NORMAL_VOL", macro="EXPANSION"),
            evidence_context={"model_available": False, "model_status": "quarantined:stale_model_panel"},
        )

        self.assertEqual(decision.adjusted_confidence, "low")
        self.assertIn("deterministic_only", decision.confidence_components["model"])
        self.assertEqual(decision.confidence_components["ownership"], "unavailable")
        self.assertTrue(any("market-wide fallback" in item for item in decision.risk_warnings))


if __name__ == "__main__":
    unittest.main()
