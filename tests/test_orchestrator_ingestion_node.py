import unittest

from investment_research.orchestration.nodes.ingestion_node import ingestion_node
from tests.xmaf_fixtures import make_ingested_signal


class FakeFeeder:
    def __init__(self):
        self.requests = []

    def fetch_all(self, request):
        self.requests.append(request)
        return [make_ingested_signal(ticker=request.ticker)]


class RaisingFeeder:
    def fetch_all(self, _request):
        raise RuntimeError("boom")


class EmptyFeeder:
    def __init__(self):
        self.requests = []

    def fetch_all(self, request):
        self.requests.append(request)
        return []


class OrchestratorIngestionNodeTests(unittest.TestCase):
    def test_fetches_missing_tickers_with_configured_lookback(self):
        feeder = FakeFeeder()
        state = ingestion_node(
            {
                "tickers": ["AAPL", "MSFT"],
                "sentiment_lookback_days": 12,
                "ingestion_feeder": feeder,
                "text_corpus_stream": {"AAPL": []},
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual([request.ticker for request in feeder.requests], ["MSFT"])
        self.assertEqual(feeder.requests[0].lookback_days, 12)
        self.assertEqual(state["ingestion_status"]["AAPL"]["status"], "provided")
        self.assertEqual(state["ingestion_status"]["MSFT"]["status"], "loaded")
        self.assertEqual(len(state["text_corpus_stream"]["MSFT"]), 1)

    def test_records_feeder_errors_without_stopping_other_nodes(self):
        state = ingestion_node(
            {
                "tickers": ["AAPL"],
                "ingestion_feeder": RaisingFeeder(),
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(state["text_corpus_stream"]["AAPL"], [])
        self.assertEqual(state["ingestion_status"]["AAPL"]["status"], "error")
        self.assertIn("AAPL", state["errors"])

    def test_empty_result_retries_once_with_wider_bounded_lookback(self):
        feeder = EmptyFeeder()
        state = ingestion_node(
            {
                "tickers": ["RELIANCE.NS"],
                "sentiment_lookback_days": 7,
                "ingestion_feeder": feeder,
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual([request.lookback_days for request in feeder.requests], [7, 14])
        self.assertEqual(
            state["ingestion_status"]["RELIANCE.NS"]["attempted_lookbacks"],
            [7, 14],
        )
        self.assertEqual(state["ingestion_status"]["RELIANCE.NS"]["status"], "empty")
        self.assertTrue(any("no sentiment evidence" in item for item in state["diagnostics"]))


if __name__ == "__main__":
    unittest.main()
