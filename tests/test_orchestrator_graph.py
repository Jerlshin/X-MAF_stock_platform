import unittest

from investment_research.orchestration.graph import build_graph
from tests.test_orchestrator_fundamental_node import make_orchestrator_snapshot
from tests.xmaf_fixtures import make_ingested_signal, make_sentiment_factor


class FakeSentimentProcessor:
    def __call__(self, state):
        return {
            "sentiment_analysis_report": make_sentiment_factor(
                ticker=state["ticker"],
                score=0.4,
                conviction=0.7,
                lookback_days=state["lookback_days"],
                regime_label=(state.get("market_regime") or {}).get("label", "UNKNOWN"),
            )
        }


class OrchestratorGraphTests(unittest.TestCase):
    def test_graph_invocation_populates_fundamental_outputs_and_report(self):
        snapshots = [
            make_orchestrator_snapshot("AAPL"),
            make_orchestrator_snapshot("MSFT", market_cap=1200.0),
            make_orchestrator_snapshot("AVGO", market_cap=1400.0),
        ]
        peers = [
            make_orchestrator_snapshot(f"PEER{index}", market_cap=1600.0 + index)
            for index in range(7)
        ]
        graph = build_graph()

        final_state = graph.invoke(
            {
                "run_id": "graph-test",
                "as_of_date": "2026-06-14",
                "horizon": "long_term",
                "tickers": ["AAPL", "MSFT", "AVGO"],
                "fundamental_snapshots": snapshots,
                "fundamental_peer_snapshots": peers,
                "text_corpus_stream": {"AAPL": [], "MSFT": [], "AVGO": []},
                "enable_combiner_llm_explanations": False,
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(len(final_state["fundamental_outputs"]), 3)
        self.assertIn("fundamental_node: scored 3/3 tickers", final_state["diagnostics"])
        self.assertIn("sentiment_node: scored 0/3 tickers", final_state["diagnostics"])
        self.assertIn("regime_node: overall=UNKNOWN, equity=UNKNOWN, vol=UNKNOWN", final_state["diagnostics"])
        self.assertIn("combiner_node: combined 3/3 recommendations", final_state["diagnostics"])
        self.assertEqual(final_state["regime_output"].overall_regime, "UNKNOWN")
        self.assertEqual(len(final_state["combined_recommendations"]), 3)
        self.assertIn("# Stock Orchestrator Run Report", final_state["report_markdown"])
        self.assertIn("## Combined Recommendations", final_state["report_markdown"])
        self.assertIn("## Fundamental Ranking", final_state["report_markdown"])
        self.assertIn("## Regime Context", final_state["report_markdown"])

    def test_graph_invocation_populates_sentiment_outputs_when_payloads_exist(self):
        snapshots = [
            make_orchestrator_snapshot("AAPL"),
            make_orchestrator_snapshot("MSFT", market_cap=1200.0),
        ]
        graph = build_graph()

        final_state = graph.invoke(
            {
                "run_id": "graph-test",
                "as_of_date": "2026-06-14",
                "horizon": "long_term",
                "tickers": ["AAPL", "MSFT"],
                "fundamental_snapshots": snapshots,
                "text_corpus_stream": {
                    "AAPL": [
                        make_ingested_signal(
                            source_name="Reuters",
                            title="AAPL demand improves",
                            body="Demand improved in channel checks.",
                        )
                    ],
                    "MSFT": [],
                },
                "sentiment_processor": FakeSentimentProcessor(),
                "enable_combiner_llm_explanations": False,
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertIn("AAPL", final_state["sentiment_outputs"])
        self.assertIn("sentiment_node: scored 1/2 tickers", final_state["diagnostics"])
        self.assertIn("## Sentiment Summary", final_state["report_markdown"])
        self.assertIn("| AAPL | +0.40 | 0.70 |", final_state["report_markdown"])
        self.assertIn("## Sentiment Evidence", final_state["report_markdown"])
        self.assertIn("News was mildly constructive.", final_state["report_markdown"])
        self.assertIn("Reuters: AAPL demand improves", final_state["report_markdown"])
        self.assertIn("## Combined Recommendations", final_state["report_markdown"])
        self.assertIn("## Regime Context", final_state["report_markdown"])


if __name__ == "__main__":
    unittest.main()
