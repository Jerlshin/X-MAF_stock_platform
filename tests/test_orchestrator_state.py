import unittest

from investment_research.orchestration.state import StockOrchestratorState


class OrchestratorStateTests(unittest.TestCase):
    def test_state_accepts_minimal_phase_one_payload(self):
        state: StockOrchestratorState = {
            "run_id": "test-run",
            "as_of_date": "2026-06-14",
            "horizon": "long_term",
            "tickers": ["AAPL", "MSFT"],
            "fundamental_snapshots": [],
            "diagnostics": [],
            "errors": {},
        }

        self.assertEqual(state["run_id"], "test-run")
        self.assertEqual(state["tickers"], ["AAPL", "MSFT"])
        self.assertEqual(state["errors"], {})


if __name__ == "__main__":
    unittest.main()

