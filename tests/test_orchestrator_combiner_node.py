import unittest

from investment_research.orchestration.nodes.combiner_node import combiner_node
from tests.test_combiner_engine import FakeExplanationClient, FailingExplanationClient
from tests.test_combiner_rules import make_fundamental, make_regime, make_sentiment


class RaisingCombinerEngine:
    def run(self, **_kwargs):
        raise RuntimeError("boom")


class OrchestratorCombinerNodeTests(unittest.TestCase):
    def test_combiner_node_attaches_recommendations(self):
        state = combiner_node(
            {
                "fundamental_outputs": [make_fundamental(alpha_score=70.0)],
                "sentiment_outputs": {"AAPL": make_sentiment(news=(0.6, 0.8))},
                "regime_output": make_regime(),
                "enable_combiner_llm_explanations": False,
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(len(state["combined_recommendations"]), 1)
        self.assertIn("combiner_node: combined 1/1 recommendations", state["diagnostics"])
        self.assertFalse(state["errors"])

    def test_combiner_node_records_engine_error(self):
        state = combiner_node(
            {
                "fundamental_outputs": [make_fundamental(alpha_score=70.0)],
                "combiner_engine": RaisingCombinerEngine(),
                "enable_combiner_llm_explanations": False,
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(state["combined_recommendations"], [])
        self.assertIn("__combiner__", state["errors"])
        self.assertIn("combiner_node: combined 0/1 recommendations", state["diagnostics"])

    def test_combiner_node_uses_ollama_explanation_client_by_default(self):
        client = FakeExplanationClient()
        state = combiner_node(
            {
                "fundamental_outputs": [make_fundamental(alpha_score=70.0)],
                "sentiment_outputs": {},
                "regime_output": make_regime(),
                "combiner_explanation_client": client,
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(len(client.calls), 1)
        self.assertEqual(state["combined_recommendations"][0].explanation_source, "ollama")

    def test_combiner_node_surfaces_ollama_fallback_reason(self):
        state = combiner_node(
            {
                "fundamental_outputs": [make_fundamental(alpha_score=70.0)],
                "sentiment_outputs": {},
                "regime_output": make_regime(),
                "combiner_explanation_client": FailingExplanationClient(),
                "diagnostics": [],
                "errors": {},
            }
        )

        self.assertEqual(state["combined_recommendations"][0].explanation_source, "fallback")
        self.assertTrue(any("ollama offline" in item for item in state["diagnostics"]))


if __name__ == "__main__":
    unittest.main()
