import unittest
from dataclasses import replace

import pandas as pd

from investment_research.agents.fundamental.pipeline import run_fundamental_agent
from investment_research.orchestration.reports.ranked_table import build_ranked_rows
from tests.test_fundamental_agent import make_snapshot


class RankedOutputTests(unittest.TestCase):
    def test_ranked_rows_are_grouped_by_market_and_sorted(self):
        first = make_snapshot("AAPL", "US", "Technology", 1000.0, [500.0, 450.0, 400.0], [150.0, 120.0, 100.0], [120.0, 100.0, 90.0], [160.0, 140.0, 120.0], [130.0, 100.0, 90.0], [170.0, 145.0, 125.0], [80.0, 82.0, 84.0], [50.0, 48.0, 46.0], [500.0, 460.0, 430.0], [220.0, 210.0, 200.0], [110.0, 108.0, 105.0])
        second = make_snapshot("MSFT", "US", "Technology", 1200.0, [480.0, 440.0, 410.0], [100.0, 95.0, 90.0], [85.0, 80.0, 75.0], [130.0, 126.0, 120.0], [60.0, 58.0, 56.0], [100.0, 98.0, 94.0], [130.0, 128.0, 126.0], [40.0, 39.0, 38.0], [430.0, 420.0, 410.0], [180.0, 178.0, 176.0], [120.0, 118.0, 116.0])
        third = make_snapshot("TCS.NS", "INDIA", "Technology", 2000.0, [900.0, 810.0, 730.0], [210.0, 180.0, 160.0], [180.0, 155.0, 135.0], [250.0, 220.0, 200.0], [175.0, 150.0, 120.0], [220.0, 200.0, 170.0], [100.0, 102.0, 105.0], [170.0, 150.0, 140.0], [700.0, 650.0, 610.0], [300.0, 280.0, 260.0], [120.0, 115.0, 110.0])
        us_references = [replace(first, ticker=f"USREF{index}") for index in range(8)]
        india_references = [replace(third, ticker=f"INREF{index}.NS") for index in range(9)]
        grouped = build_ranked_rows(
            run_fundamental_agent([
                first,
                second,
                third,
                *us_references,
                *india_references,
            ])
        )
        self.assertEqual(set(grouped.keys()), {"US", "INDIA"})
        self.assertGreaterEqual(grouped["US"][0]["alpha_score"], grouped["US"][1]["alpha_score"])
        self.assertTrue(grouped["US"][0]["evidence"])

    def test_ranked_rows_prefer_model_ensemble_rank_when_available(self):
        class FakeModelScorer:
            def score_universe(self, _feature_frame):
                return pd.DataFrame(
                    {
                        "ticker": ["AAPL", "MSFT"],
                        "model_score_12m": [0.2, 0.9],
                        "model_score_blend": [0.3, 0.8],
                        "model_rank_12m": [0.2, 1.0],
                        "model_rank_blend": [0.3, 1.0],
                        "model_ensemble_score": [0.25, 1.0],
                        "model_ensemble_rank": [0.5, 1.0],
                        "model_rank_gap": [0.1, 0.0],
                        "model_consensus_flag": [False, True],
                        "model_disagreement_flag": [False, False],
                        "model_confidence_bucket": ["MEDIUM", "HIGH"],
                        "model_ensemble_method": ["weighted_rank_60_40", "weighted_rank_60_40"],
                        "model_artifact_versions": [{"primary": "test"}, {"primary": "test"}],
                    }
                )

        first = make_snapshot("AAPL", "US", "Technology", 1000.0, [500.0, 450.0, 400.0], [150.0, 120.0, 100.0], [120.0, 100.0, 90.0], [160.0, 140.0, 120.0], [130.0, 100.0, 90.0], [170.0, 145.0, 125.0], [80.0, 82.0, 84.0], [50.0, 48.0, 46.0], [500.0, 460.0, 430.0], [220.0, 210.0, 200.0], [110.0, 108.0, 105.0])
        second = make_snapshot("MSFT", "US", "Technology", 1200.0, [480.0, 440.0, 410.0], [100.0, 95.0, 90.0], [85.0, 80.0, 75.0], [130.0, 126.0, 120.0], [60.0, 58.0, 56.0], [100.0, 98.0, 94.0], [130.0, 128.0, 126.0], [40.0, 39.0, 38.0], [430.0, 420.0, 410.0], [180.0, 178.0, 176.0], [120.0, 118.0, 116.0])

        grouped = build_ranked_rows(
            run_fundamental_agent(
                [first, second],
                model_feature_frame=pd.DataFrame({"ticker": ["AAPL", "MSFT"]}),
                model_scorer=FakeModelScorer(),
            )
        )

        self.assertEqual(grouped["US"][0]["ticker"], "MSFT")
        self.assertEqual(grouped["US"][0]["model_confidence_bucket"], "HIGH")
        self.assertEqual(grouped["US"][0]["model_signal"]["signal_type"], "validated_ensemble_rank")
        self.assertFalse(grouped["US"][0]["model_signal"]["is_forecast"])


if __name__ == "__main__":
    unittest.main()
