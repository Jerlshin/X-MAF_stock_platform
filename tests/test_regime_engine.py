import unittest

import numpy as np
import pandas as pd

from investment_research.orchestration.regime.engine import RegimeClassifierEngine
from investment_research.orchestration.regime.feature_builder import build_regime_features
from investment_research.orchestration.regime.schemas import RegimeFeatures


def make_price_frame(values):
    index = pd.date_range("2024-01-01", periods=len(values), freq="B")
    close = pd.Series(values, index=index)
    return pd.DataFrame(
        {
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
        },
        index=index,
    )


class RegimeEngineTests(unittest.TestCase):
    def test_engine_uses_supplied_features(self):
        features = RegimeFeatures(
            index_return_6m=0.14,
            drawdown_6m=-0.03,
            vix_level=12.0,
            vix_low_threshold=15.0,
            vix_high_threshold=25.0,
            rate_change_6m=0.55,
        )

        output = RegimeClassifierEngine().run(features=features)

        self.assertEqual(output.overall_regime, "RISK_ON")
        self.assertEqual(output.rate_regime, "TIGHTENING")
        self.assertEqual(output.confidence, 0.75)
        self.assertAlmostEqual(output.features_used["index_return_6m"], 0.14)

    def test_engine_builds_features_from_frames(self):
        price_frame = make_price_frame(np.linspace(100.0, 125.0, 220))
        vix_frame = pd.DataFrame(
            {"Close": np.linspace(14.0, 18.0, 220)},
            index=price_frame.index,
        )

        output = RegimeClassifierEngine().run(price_frame=price_frame, vix_frame=vix_frame)

        self.assertEqual(output.equity_trend_regime, "BULL")
        self.assertIn(output.volatility_regime, {"NORMAL_VOL", "HIGH_VOL"})
        self.assertGreaterEqual(output.confidence, 0.50)

    def test_engine_handles_empty_features_without_crashing(self):
        output = RegimeClassifierEngine().run()

        self.assertEqual(output.overall_regime, "UNKNOWN")
        self.assertEqual(output.confidence, 0.0)
        self.assertTrue(output.diagnostics)

    def test_feature_builder_uses_macro_frame(self):
        dates = pd.to_datetime(["2024-01-31", "2024-02-29", "2024-03-31", "2024-04-30", "2024-05-31", "2024-06-30", "2024-07-31"])
        macro = pd.DataFrame(
            {
                "DGS10": [4.0, 4.1, 4.2, 4.1, 4.0, 3.9, 3.8],
                "DGS2": [4.5, 4.5, 4.5, 4.4, 4.3, 4.2, 4.1],
                "FEDFUNDS": [5.0, 5.0, 5.0, 5.1, 5.2, 5.4, 5.7],
            },
            index=dates,
        )

        features = build_regime_features(macro_frame=macro)

        self.assertAlmostEqual(features.yield_curve_slope, -0.3)
        self.assertAlmostEqual(features.rate_change_6m, 0.7)


if __name__ == "__main__":
    unittest.main()
