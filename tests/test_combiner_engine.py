import unittest

from investment_research.orchestration.combiner.engine import CombinerEngine
from investment_research.orchestration.combiner.llm_provider import choose_ollama_model
from tests.test_combiner_rules import make_fundamental, make_regime, make_sentiment


class FakeExplanationClient:
    model = "llama3.1"

    def __init__(self):
        self.calls = []

    def generate(self, system_prompt, user_prompt):
        self.calls.append((system_prompt, user_prompt))
        return "Fixture explanation using only provided facts."


class FailingExplanationClient:
    model = "llama3.1"

    def generate(self, _system_prompt, _user_prompt):
        raise RuntimeError("ollama offline")


class CombinerEngineTests(unittest.TestCase):
    def test_engine_returns_sorted_recommendations(self):
        outputs = [
            make_fundamental("LOW", alpha_score=42.0),
            make_fundamental("HIGH", alpha_score=72.0),
        ]

        recommendations = CombinerEngine().run(
            fundamental_outputs=outputs,
            sentiment_outputs={},
            regime_output=make_regime(),
        )

        self.assertEqual([item.ticker for item in recommendations], ["HIGH", "LOW"])
        self.assertEqual(recommendations[0].explanation_source, "deterministic")
        self.assertIn("Step 1 - Business score", recommendations[0].explanation)
        self.assertIn("Plain takeaway", recommendations[0].explanation)

    def test_engine_uses_mocked_ollama_client(self):
        client = FakeExplanationClient()

        recommendations = CombinerEngine(enable_llm_explanations=True, explanation_client=client).run(
            fundamental_outputs=[make_fundamental(alpha_score=70.0)],
            sentiment_outputs={"AAPL": make_sentiment(news=(0.7, 0.8))},
            regime_output=make_regime(),
        )

        self.assertEqual(len(client.calls), 1)
        system_prompt, user_prompt = client.calls[0]
        self.assertIn("simple language", system_prompt)
        self.assertIn("Investment horizon", user_prompt)
        self.assertIn("Step 1 - Business score", user_prompt)
        self.assertIn("Plain takeaway", user_prompt)
        self.assertEqual(recommendations[0].explanation_source, "ollama")
        self.assertEqual(recommendations[0].explanation_model, "llama3.1")
        self.assertIn("Fixture explanation", recommendations[0].explanation)

    def test_engine_falls_back_when_ollama_fails(self):
        recommendations = CombinerEngine(enable_llm_explanations=True, explanation_client=FailingExplanationClient()).run(
            fundamental_outputs=[make_fundamental(alpha_score=70.0)],
            sentiment_outputs={},
            regime_output=make_regime(),
        )

        self.assertEqual(recommendations[0].explanation_source, "fallback")
        self.assertTrue(any("combiner_llm" in item for item in recommendations[0].diagnostics))

    def test_choose_ollama_model_prefers_llama31_when_available(self):
        model = choose_ollama_model(["qwen2.5:7b", "llama3.1", "gemma2:9b"])

        self.assertEqual(model, "llama3.1")

    def test_choose_ollama_model_uses_requested_override(self):
        model = choose_ollama_model(["llama3.1"], requested_model="qwen2.5:7b")

        self.assertEqual(model, "qwen2.5:7b")


if __name__ == "__main__":
    unittest.main()
