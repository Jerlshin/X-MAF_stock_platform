import unittest

from tests.test_combiner_rules import make_fundamental, make_regime, make_sentiment
from investment_research.orchestration.combiner.rules import combine_signals


class ScoreAttributionTests(unittest.TestCase):
    def test_waterfall_reconciles_with_cap_adjustment(self):
        decision = combine_signals(
            make_fundamental(alpha_score=99.0, confidence="high"),
            make_sentiment(news=(1.0, 1.0), social=(1.0, 1.0)),
            make_regime(overall="RISK_ON", volatility="LOW_VOL", macro="EXPANSION"),
            investment_horizon="short_term",
        )

        self.assertEqual(decision.combined_score, 100.0)
        self.assertTrue(
            any(item.key == "score_cap" for item in decision.score_contributions)
        )
        self.assertAlmostEqual(
            sum(item.points for item in decision.score_contributions),
            decision.combined_score,
            places=12,
        )

    def test_boundary_panel_reports_adjacent_labels(self):
        decision = combine_signals(
            make_fundamental(alpha_score=48.0),
            None,
            make_regime(overall="MIXED", volatility="NORMAL_VOL", macro="EXPANSION"),
            investment_horizon="long_term",
        )
        self.assertEqual(
            decision.boundary_distances["next_upgrade_label"],
            "BUY",
        )
        self.assertIsInstance(decision.near_boundary, bool)


if __name__ == "__main__":
    unittest.main()
