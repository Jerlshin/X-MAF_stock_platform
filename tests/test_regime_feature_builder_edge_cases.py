import unittest

import numpy as np
import pandas as pd

from investment_research.orchestration.regime.engine import RegimeClassifierEngine
from investment_research.orchestration.regime.feature_builder import (
    _filter_vix_threshold_window,
    build_regime_features,
)
from investment_research.orchestration.regime.rules import classify_rates, classify_volatility
from investment_research.orchestration.regime.schemas import RegimeFeatures


def make_ohlc(values, start="2024-01-01"):
    index = pd.date_range(start, periods=len(values), freq="B")
    close = pd.Series(values, index=index)
    return pd.DataFrame({"High": close + 1.0, "Low": close - 1.0, "Close": close}, index=index)


class RegimeFeatureBuilderEdgeCaseTests(unittest.TestCase):
    def test_equity_boundaries_are_strict(self):
        output = RegimeClassifierEngine().run(
            features=RegimeFeatures(index_return_6m=0.08, drawdown_6m=-0.10, vix_level=20.0)
        )

        self.assertEqual(output.equity_trend_regime, "SIDEWAYS")

        output = RegimeClassifierEngine().run(
            features=RegimeFeatures(index_return_6m=-0.08, drawdown_6m=-0.20, vix_level=20.0)
        )

        self.assertEqual(output.equity_trend_regime, "SIDEWAYS")

    def test_vix_and_rate_boundaries(self):
        self.assertEqual(
            classify_volatility(RegimeFeatures(vix_level=25.0, vix_high_threshold=25.0, vix_low_threshold=15.0)).regime,
            "HIGH_VOL",
        )
        self.assertEqual(
            classify_volatility(RegimeFeatures(vix_level=15.0, vix_high_threshold=25.0, vix_low_threshold=15.0)).regime,
            "LOW_VOL",
        )
        self.assertEqual(classify_rates(RegimeFeatures(rate_change_6m=0.50)).regime, "NEUTRAL")
        self.assertEqual(classify_rates(RegimeFeatures(rate_change_6m=-0.50)).regime, "NEUTRAL")

    def test_nan_values_are_treated_as_missing(self):
        output = RegimeClassifierEngine().run(
            features=RegimeFeatures(index_return_6m=np.nan, drawdown_6m=np.nan, vix_level=np.nan)
        )

        self.assertEqual(output.equity_trend_regime, "UNKNOWN")
        self.assertEqual(output.volatility_regime, "UNKNOWN")
        self.assertEqual(output.confidence, 0.0)

    def test_short_vix_history_uses_fallback_thresholds(self):
        vix = pd.DataFrame({"Close": [14.0, 16.0, 18.0]})

        features = build_regime_features(vix_frame=vix)

        self.assertEqual(features.vix_low_threshold, 15.0)
        self.assertEqual(features.vix_high_threshold, 25.0)
        self.assertEqual(features.vix_level, 18.0)

    def test_adaptive_vix_thresholds_exclude_extreme_spikes(self):
        index = pd.date_range("2024-01-01", periods=252, freq="B")
        normal_values = np.linspace(12.0, 20.0, 239)
        spike_values = np.full(12, 82.0)
        values = np.concatenate([normal_values, spike_values, [18.0]])
        vix = pd.DataFrame({"Close": values}, index=index)

        features = build_regime_features(vix_frame=vix)

        self.assertEqual(features.vix_level, 18.0)
        self.assertLess(features.vix_high_threshold, 19.0)

    def test_vix_spike_filter_keeps_original_window_if_too_much_would_be_removed(self):
        index = pd.date_range("2024-01-01", periods=66, freq="B")
        values = pd.Series(np.concatenate([np.full(62, 15.0), np.full(4, 90.0)]), index=index)

        filtered = _filter_vix_threshold_window(values)

        self.assertEqual(len(filtered), 66)
        self.assertEqual(filtered.max(), 90.0)

    def test_vix_spike_filter_keeps_constant_series(self):
        index = pd.date_range("2024-01-01", periods=80, freq="B")
        values = pd.Series(np.full(80, 15.0), index=index)

        filtered = _filter_vix_threshold_window(values)

        self.assertEqual(len(filtered), 80)
        self.assertTrue((filtered == 15.0).all())

    def test_as_of_date_filters_future_price_observations(self):
        historical = np.linspace(100.0, 120.0, 180)
        future_crash = np.full(20, 50.0)
        frame = make_ohlc(np.concatenate([historical, future_crash]))
        as_of_date = frame.index[179].date().isoformat()

        features = build_regime_features(as_of_date=as_of_date, price_frame=frame)

        self.assertGreater(features.index_return_6m, 0.0)
        self.assertGreater(features.drawdown_6m, -0.05)

    def test_missing_close_column_returns_unknown_safe_features(self):
        frame = pd.DataFrame(
            {
                "High": [101.0, 102.0, 103.0],
                "Low": [99.0, 100.0, 101.0],
            },
            index=pd.date_range("2024-01-01", periods=3, freq="B"),
        )

        features = build_regime_features(price_frame=frame)

        self.assertIsNone(features.index_return_6m)
        self.assertIsNone(features.drawdown_6m)
        self.assertIsNone(features.adx_14)

    def test_zero_start_price_blocks_return_calculation(self):
        values = np.linspace(100.0, 120.0, 130)
        values[3] = 0.0
        frame = make_ohlc(values)

        features = build_regime_features(price_frame=frame)

        self.assertIsNone(features.index_return_6m)

    def test_multiindex_price_frame_is_supported(self):
        index = pd.date_range("2024-01-01", periods=220, freq="B")
        close = pd.Series(np.linspace(100.0, 125.0, 220), index=index)
        frame = pd.DataFrame(
            {
                ("High", "SPY"): close + 1.0,
                ("Low", "SPY"): close - 1.0,
                ("Close", "SPY"): close,
            },
            index=index,
        )

        features = build_regime_features(price_frame=frame)

        self.assertGreater(features.index_return_6m, 0.0)
        self.assertIsNotNone(features.adx_14)

    def test_macro_direct_columns_take_precedence(self):
        macro = pd.DataFrame(
            {
                "yield_curve_slope": [-0.2],
                "rate_change_6m": [0.75],
                "DGS10": [5.0],
                "DGS2": [1.0],
                "FEDFUNDS": [5.0],
            },
            index=[pd.Timestamp("2024-08-01")],
        )

        features = build_regime_features(macro_frame=macro)

        self.assertEqual(features.yield_curve_slope, -0.2)
        self.assertEqual(features.rate_change_6m, 0.75)

    def test_large_frame_builds_features_without_changing_contract(self):
        frame = make_ohlc(np.linspace(100.0, 200.0, 5_000), start="2005-01-03")
        vix = pd.DataFrame({"Close": np.linspace(12.0, 20.0, 5_000)}, index=frame.index)

        output = RegimeClassifierEngine().run(price_frame=frame, vix_frame=vix)

        self.assertIn(output.overall_regime, {"RISK_ON", "RISK_OFF", "MIXED", "UNKNOWN"})
        self.assertIn("index_return_6m", output.features_used)


if __name__ == "__main__":
    unittest.main()
