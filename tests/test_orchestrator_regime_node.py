import unittest

from investment_research.orchestration.nodes.regime_node import regime_node
from investment_research.orchestration.regime.schemas import RegimeNodeOutput


class FakeRegimeEngine:
    def run(self, **_kwargs):
        return RegimeNodeOutput(
            equity_trend_regime="BULL",
            volatility_regime="NORMAL_VOL",
            rate_regime="UNKNOWN",
            macro_growth_regime="UNKNOWN",
            overall_regime="RISK_ON",
            confidence=0.50,
            drivers=["fixture regime"],
            features_used={"index_return_6m": 0.12},
            diagnostics=["fixture"],
        )


class RaisingRegimeEngine:
    def run(self, **_kwargs):
        raise RuntimeError("boom")


class OrchestratorRegimeNodeTests(unittest.TestCase):
    def test_regime_node_attaches_output_and_diagnostic(self):
        state = regime_node(
            {
                "run_id": "regime-test",
                "as_of_date": "2026-06-14",
                "tickers": ["AAPL"],
                "regime_engine": FakeRegimeEngine(),
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(state["regime_output"].overall_regime, "RISK_ON")
        self.assertIn("regime_node: overall=RISK_ON, equity=BULL, vol=NORMAL_VOL", state["diagnostics"])
        self.assertFalse(state["errors"])

    def test_regime_node_falls_back_on_engine_error(self):
        state = regime_node(
            {
                "run_id": "regime-test",
                "as_of_date": "2026-06-14",
                "tickers": ["AAPL"],
                "regime_engine": RaisingRegimeEngine(),
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(state["regime_output"].overall_regime, "UNKNOWN")
        self.assertIn("__regime__", state["errors"])
        self.assertIn("regime_node: overall=UNKNOWN, equity=UNKNOWN, vol=UNKNOWN", state["diagnostics"])


if __name__ == "__main__":
    unittest.main()
