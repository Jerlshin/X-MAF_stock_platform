import unittest
from unittest.mock import patch

from investment_research.orchestration.nodes.fundamental_node import fundamental_node
from tests.test_fundamental_agent import make_snapshot


def make_orchestrator_snapshot(ticker, market_cap=1000.0):
    return make_snapshot(
        ticker=ticker,
        market="US",
        sector="Technology",
        market_cap=market_cap,
        revenue_values=[500.0, 450.0, 400.0],
        operating_income_values=[150.0, 120.0, 100.0],
        net_income_values=[120.0, 100.0, 90.0],
        ebitda_values=[160.0, 140.0, 120.0],
        fcf_values=[130.0, 100.0, 90.0],
        ocf_values=[170.0, 145.0, 125.0],
        debt_values=[80.0, 82.0, 84.0],
        cash_values=[50.0, 48.0, 46.0],
        equity_values=[500.0, 460.0, 430.0],
        current_assets_values=[220.0, 210.0, 200.0],
        current_liabilities_values=[110.0, 108.0, 105.0],
    )


class OrchestratorFundamentalNodeTests(unittest.TestCase):
    def test_node_scores_full_universe_once(self):
        snapshots = [
            make_orchestrator_snapshot("AAPL"),
            make_orchestrator_snapshot("MSFT", market_cap=1200.0),
            make_orchestrator_snapshot("AVGO", market_cap=1400.0),
        ]

        with patch("investment_research.orchestration.nodes.fundamental_node.run_fundamental_agent") as mocked:
            mocked.return_value = ["output"]
            state = fundamental_node(
                {
                    "run_id": "test",
                    "tickers": ["AAPL", "MSFT", "AVGO"],
                    "fundamental_snapshots": snapshots,
                    "diagnostics": [],
                    "errors": {},
                }
            )

        mocked.assert_called_once()
        called_snapshots = mocked.call_args.args[0]
        self.assertEqual(called_snapshots, snapshots)
        self.assertEqual(mocked.call_args.kwargs["market"], "US")
        self.assertEqual(state["fundamental_outputs"], ["output"])
        self.assertIn("fundamental_node: scored 1/3 tickers", state["diagnostics"])

    def test_node_passes_market_to_fundamental_agent(self):
        snapshots = [make_orchestrator_snapshot("TCS.NS")]

        with patch("investment_research.orchestration.nodes.fundamental_node.run_fundamental_agent") as mocked:
            mocked.return_value = ["output"]
            fundamental_node(
                {
                    "run_id": "test",
                    "market": "INDIA",
                    "tickers": ["TCS.NS"],
                    "fundamental_snapshots": snapshots,
                    "diagnostics": [],
                    "errors": {},
                }
            )

        self.assertEqual(mocked.call_args.kwargs["market"], "INDIA")

    def test_node_runs_real_fundamental_agent(self):
        snapshots = [
            make_orchestrator_snapshot("AAPL"),
            make_orchestrator_snapshot("MSFT", market_cap=1200.0),
            make_orchestrator_snapshot("AVGO", market_cap=1400.0),
        ]

        state = fundamental_node(
            {
                "run_id": "test",
                "tickers": ["AAPL", "MSFT", "AVGO"],
                "fundamental_snapshots": snapshots,
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(len(state["fundamental_outputs"]), 3)
        self.assertFalse(state["errors"])
        self.assertTrue(state["diagnostics"])

    def test_node_records_invalid_snapshot_without_crashing(self):
        valid = make_orchestrator_snapshot("AAPL")
        state = fundamental_node(
            {
                "run_id": "test",
                "tickers": ["AAPL", "BAD"],
                "fundamental_snapshots": [valid, object()],
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(len(state["fundamental_outputs"]), 1)
        self.assertIn("snapshot_1", state["errors"])
        self.assertIn("fundamental_node: scored 1/2 tickers", state["diagnostics"])


if __name__ == "__main__":
    unittest.main()
