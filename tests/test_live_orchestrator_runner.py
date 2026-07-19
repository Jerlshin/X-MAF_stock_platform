import unittest
from pathlib import Path

from investment_research.orchestration.live_runner import (
    DEFAULT_INDIA_MODEL_FEATURE_PANEL,
    available_india_tickers,
    available_market_tickers,
    default_model_feature_panel_for_market,
    normalize_market,
    parse_tickers,
)


class LiveOrchestratorRunnerUtilityTests(unittest.TestCase):
    def test_parse_tickers_accepts_commas_spaces_and_dedupes(self):
        self.assertEqual(parse_tickers(["googl, msft", "AAPL", "msft"]), ["GOOGL", "MSFT", "AAPL"])

    def test_parse_tickers_adds_nse_suffix_for_india_mode(self):
        self.assertEqual(
            parse_tickers(["reliance, TCS.NS", "hdfcbank"], market="india"),
            ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS"],
        )

    def test_normalize_market_accepts_india_alias(self):
        self.assertEqual(normalize_market("IN"), "INDIA")

    def test_default_model_feature_panel_is_market_specific(self):
        self.assertIsNone(default_model_feature_panel_for_market("US"))
        configured_path = Path(DEFAULT_INDIA_MODEL_FEATURE_PANEL)
        resolved = default_model_feature_panel_for_market("INDIA")
        self.assertIn("data/datasets/india/lambdamart/v3_bhavcopy", str(configured_path))
        self.assertEqual(resolved, configured_path if configured_path.exists() else None)

    def test_available_us_tickers_exposes_project_universe(self):
        rows = available_market_tickers("US")
        symbols = {row["symbol"] for row in rows}

        self.assertIn("AAPL", symbols)
        self.assertIn("MSFT", symbols)
        self.assertIn("GOOGL", symbols)
        self.assertGreaterEqual(len(rows), 100)

    def test_available_india_tickers_exposes_model_panel_universe(self):
        rows = available_india_tickers()
        symbols = {row["symbol"] for row in rows}

        self.assertIn("TCS.NS", symbols)
        self.assertTrue(all(symbol.endswith(".NS") or "." in symbol for symbol in symbols))
        # Before the user moves the India dataset into the reserved path, the
        # runtime exposes its built-in liquid-universe fallback.
        self.assertGreaterEqual(len(rows), 10)


if __name__ == "__main__":
    unittest.main()
