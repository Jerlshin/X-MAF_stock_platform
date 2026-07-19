import unittest

from investment_research.xmaf.connectors.schemas import IngestedSignal, IngestionRequest
from investment_research.xmaf.state_machine.nodes.sentiment_node.engine import SentimentNode
from investment_research.xmaf.state_machine.nodes.sentiment_node.schemas import SentimentAlphaFactor
from tests.xmaf_fixtures import make_ingested_signal


class SentimentEngineContractTests(unittest.TestCase):
    def test_ingestion_contract_normalizes_ticker_and_signal(self):
        request = IngestionRequest(ticker="aapl", lookback_days=5)
        signal = IngestedSignal.model_validate(make_ingested_signal())

        self.assertEqual(request.ticker, "AAPL")
        self.assertEqual(signal.source_name, "fixture_news")
        self.assertEqual(signal.tickers, ["AAPL"])

    def test_sentiment_node_returns_versioned_factor_for_empty_stream(self):
        result = SentimentNode()(
            {
                "ticker": "AAPL",
                "lookback_days": 7,
                "text_corpus_stream": [],
                "market_regime": {"label": "STABLE_BULL"},
            }
        )
        factor = SentimentAlphaFactor.model_validate(result["sentiment_analysis_report"])

        self.assertEqual(factor.ticker, "AAPL")
        self.assertEqual(factor.schema_version, "1.0")
        self.assertEqual(factor.regime.label, "STABLE_BULL")
        self.assertEqual(factor.composite_score, 0.0)

    def test_sentiment_node_degrades_to_neutral_on_bad_payload(self):
        result = SentimentNode()(
            {"ticker": "AAPL", "lookback_days": 7, "text_corpus_stream": [object()]}
        )
        factor = SentimentAlphaFactor.model_validate(result["sentiment_analysis_report"])

        self.assertEqual(factor.composite_score, 0.0)
        self.assertEqual(factor.conviction, 0.0)


if __name__ == "__main__":
    unittest.main()
