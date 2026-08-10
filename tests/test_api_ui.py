"""Smoke tests for the FastAPI entry point and browser assets."""

from __future__ import annotations

import unittest

try:
    from fastapi.testclient import TestClient

    from investment_research.api import app
except ImportError:  # pragma: no cover - API dependencies are optional
    TestClient = None
    app = None


@unittest.skipIf(TestClient is None, "Install the optional API dependencies")
class ApiUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)

    def test_ui_and_static_assets_are_served(self) -> None:
        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn('/ui/styles.css', index.text)
        self.assertIn('/ui/app.js', index.text)
        self.assertIn('/ui/screener.js', index.text)

        stylesheet = self.client.get("/ui/styles.css")
        script = self.client.get("/ui/app.js")
        screener_script = self.client.get("/ui/screener.js")
        self.assertEqual(stylesheet.status_code, 200)
        self.assertEqual(script.status_code, 200)
        self.assertEqual(screener_script.status_code, 200)
        self.assertIn(".shell", stylesheet.text)
        self.assertIn("async function runReport", script.text)
        self.assertIn('id="reportAudience"', index.text)
        self.assertIn('id="retailReport"', index.text)
        self.assertIn('id="indexFilter"', index.text)
        self.assertIn('id="sectorFilter"', index.text)
        self.assertIn('id="tickerFilterSummary"', index.text)
        self.assertIn('id="screenerView"', index.text)
        self.assertIn('id="marketChart"', index.text)
        self.assertIn("report_audience", script.text)
        self.assertIn("populateTickerFilters", script.text)
        self.assertIn("filteredTickers", script.text)
        self.assertIn(".retail-callout", stylesheet.text)
        self.assertIn(".stock-filter-grid", stylesheet.text)
        self.assertIn("loadScreenerList", screener_script.text)
        self.assertIn("renderCandlestickChart", screener_script.text)
        self.assertIn(".screener-layout", stylesheet.text)

    def test_ticker_api_is_available_to_the_ui(self) -> None:
        response = self.client.get("/api/tickers?market=US")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["market"], "US")
        self.assertGreater(payload["count"], 0)
        apple = next(item for item in payload["tickers"] if item["symbol"] == "AAPL")
        self.assertIn("sector", apple)
        self.assertIn("indices", apple)
        self.assertIn("S&P 500", apple["indices"])
        self.assertIn("Nasdaq 100", apple["indices"])
        self.assertIn("Dow Jones 30", apple["indices"])

    def test_india_ticker_api_exposes_index_and_sector_filters(self) -> None:
        response = self.client.get("/api/tickers?market=INDIA")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        reliance = next(item for item in payload["tickers"] if item["symbol"] == "RELIANCE.NS")
        self.assertTrue(reliance["sector"])
        self.assertIn("India Liquid Top 500", reliance["indices"])
        self.assertIn("NIFTY 50", reliance["indices"])

    def test_failed_report_worker_does_not_take_down_api(self) -> None:
        failed_report = self.client.post(
            "/api/report",
            json={
                "tickers": ["NO_CACHE_TEST.NS"],
                "market": "INDIA",
                "horizon": "long_term",
                "refresh_data": False,
                "include_macro": False,
            },
        )
        self.assertEqual(failed_report.status_code, 500)
        self.assertIn("No fundamental snapshots", failed_report.json()["detail"])

        healthy_response = self.client.get("/api/tickers?market=INDIA")
        self.assertEqual(healthy_response.status_code, 200)

    def test_report_audience_is_validated_before_running_pipeline(self) -> None:
        response = self.client.post(
            "/api/report",
            json={
                "tickers": ["AAPL"],
                "market": "US",
                "report_audience": "expert",
            },
        )
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
