import unittest

from investment_research.orchestration.nodes.sentiment_node import sentiment_node, xmaf_regime_context
from investment_research.orchestration.regime.schemas import RegimeNodeOutput
from tests.xmaf_fixtures import make_ingested_signal, make_sentiment_factor


class FakeSentimentProcessor:
    def __init__(self):
        self.calls = []

    def __call__(self, state):
        self.calls.append(state)
        factor = make_sentiment_factor(
            ticker=state["ticker"],
            lookback_days=state["lookback_days"],
            regime_label=(state.get("market_regime") or {}).get("label", "UNKNOWN"),
            score=0.6,
            conviction=0.8,
        )
        return {"sentiment_analysis_report": factor}


def _regime(**overrides):
    values = {
        "equity_trend_regime": "BULL",
        "volatility_regime": "LOW_VOL",
        "rate_regime": "NEUTRAL",
        "macro_growth_regime": "EXPANSION",
        "overall_regime": "RISK_ON",
        "confidence": 1.0,
        "drivers": [],
        "features_used": {"index_volatility_3m": 0.2},
        "diagnostics": [],
    }
    values.update(overrides)
    return RegimeNodeOutput(**values)


class OrchestratorSentimentNodeTests(unittest.TestCase):
    def test_sentiment_node_scores_only_tickers_with_ingested_signals(self):
        processor = FakeSentimentProcessor()
        state = sentiment_node(
            {
                "run_id": "sentiment-test",
                "tickers": ["AAPL", "MSFT"],
                "sentiment_lookback_days": 10,
                "text_corpus_stream": {"AAPL": [make_ingested_signal()]},
                "sentiment_processor": processor,
                "regime_output": _regime(),
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertIn("AAPL", state["sentiment_outputs"])
        self.assertNotIn("MSFT", state["sentiment_outputs"])
        self.assertEqual(state["sentiment_outputs"]["AAPL"].composite_score, 0.6)
        self.assertEqual(processor.calls[0]["market_regime"]["label"], "STABLE_BULL")
        self.assertEqual(processor.calls[0]["lookback_days"], 10)
        self.assertIn("sentiment_node: scored 1/2 tickers", state["diagnostics"])
        self.assertFalse(state["errors"])

    def test_sentiment_node_records_contract_errors(self):
        state = sentiment_node(
            {
                "run_id": "sentiment-test",
                "tickers": ["AAPL"],
                "text_corpus_stream": {"AAPL": [object()]},
                "sentiment_processor": FakeSentimentProcessor(),
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(state["sentiment_outputs"], {})
        self.assertIn("AAPL", state["errors"])
        self.assertIn("sentiment_node: scored 0/1 tickers", state["diagnostics"])

    def test_regime_mapping_prioritizes_high_volatility_panic(self):
        context = xmaf_regime_context(
            _regime(
                equity_trend_regime="BEAR",
                volatility_regime="HIGH_VOL",
                overall_regime="RISK_OFF",
            )
        )

        self.assertEqual(context["label"], "HIGH_VOL_PANIC")


if __name__ == "__main__":
    unittest.main()
