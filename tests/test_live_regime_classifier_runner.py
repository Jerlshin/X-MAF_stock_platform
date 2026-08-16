import unittest
import numpy as np
import pandas as pd

from investment_research.data.acquisition.us.market_data import RegimeMarketData
from investment_research.orchestration.regime_cli import render_output, run_regime_check


def make_price_frame(values):
    index = pd.date_range("2025-01-02", periods=len(values), freq="B")
    close = pd.Series(values, index=index)
    return pd.DataFrame({"High": close + 1.0, "Low": close - 1.0, "Close": close}, index=index)


class FakeMarketDataService:
    def __init__(self):
        self.calls = []

    def get_regime_inputs(self, **kwargs):
        self.calls.append(kwargs)
        index = pd.date_range("2025-01-02", periods=220, freq="B")
        return RegimeMarketData(
            price_frame=make_price_frame(np.linspace(100.0, 130.0, 220)),
            vix_frame=pd.DataFrame({"Close": np.linspace(14.0, 17.0, 220)}, index=index),
            macro_frame=pd.DataFrame(
                {
                    "yield_curve_slope": [0.4],
                    "rate_change_6m": [0.1],
                },
                index=[index[-1]],
            ),
            source_status={"price:SPY": "cache", "price:^VIX": "cache", "fred:DGS10": "cache"},
        )


class LiveRegimeClassifierRunnerTests(unittest.TestCase):
    def test_offline_fixture_runs_real_engine_path(self):
        output = run_regime_check(include_macro=True, offline_fixture=True)

        self.assertEqual(output.equity_trend_regime, "BULL")
        self.assertIn(output.volatility_regime, {"NORMAL_VOL", "HIGH_VOL"})
        self.assertEqual(output.rate_regime, "TIGHTENING")
        self.assertGreaterEqual(output.confidence, 0.75)
        self.assertIn("index_return_6m", output.features_used)

    def test_render_output_includes_core_sections(self):
        output = run_regime_check(include_macro=False, offline_fixture=True)
        rendered = render_output(output, as_of_date="2026-06-18", include_macro=False)

        self.assertIn("=== Live Regime Classifier ===", rendered)
        self.assertIn("Regimes:", rendered)
        self.assertIn("Drivers:", rendered)
        self.assertIn("Features:", rendered)

    def test_live_path_uses_market_data_service_frames(self):
        service = FakeMarketDataService()

        output = run_regime_check(include_macro=True, offline_fixture=False, market_data_service=service)

        self.assertEqual(len(service.calls), 1)
        self.assertEqual(output.equity_trend_regime, "BULL")
        self.assertTrue(any("market_data:price:SPY=cache" in item for item in output.diagnostics))


if __name__ == "__main__":
    unittest.main()
