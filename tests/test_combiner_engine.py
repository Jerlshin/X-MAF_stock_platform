import unittest
from unittest.mock import patch

from investment_research.orchestration.combiner.engine import CombinerEngine
from investment_research.orchestration.combiner.llm_provider import (
    DEFAULT_OLLAMA_TIMEOUT_SECONDS,
    OllamaExplanationClient,
    build_default_ollama_client,
    choose_ollama_model,
)
from investment_research.orchestration.reports.peer_review_report import render_report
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

    def test_default_ollama_client_accepts_positive_timeout_override(self):
        with patch.dict("os.environ", {"COMBINER_OLLAMA_TIMEOUT_SECONDS": "45"}):
            client = build_default_ollama_client()

        self.assertEqual(client.timeout_seconds, 45.0)

    def test_default_ollama_client_rejects_invalid_timeout_override(self):
        for value in ("invalid", "0", "-2", "nan"):
            with self.subTest(value=value), patch.dict(
                "os.environ", {"COMBINER_OLLAMA_TIMEOUT_SECONDS": value}
            ):
                client = build_default_ollama_client()
                self.assertEqual(client.timeout_seconds, DEFAULT_OLLAMA_TIMEOUT_SECONDS)

    def test_ollama_timeout_has_actionable_error(self):
        client = OllamaExplanationClient(timeout_seconds=1)
        with patch(
            "investment_research.orchestration.combiner.llm_provider.urllib.request.urlopen",
            side_effect=TimeoutError,
        ):
            with self.assertRaisesRegex(RuntimeError, "timed out after 1 seconds"):
                client.generate("system", "user")

    def test_report_explains_llm_fallback_and_missing_transcript(self):
        recommendation = CombinerEngine(
            enable_llm_explanations=True,
            explanation_client=FailingExplanationClient(),
        ).run(
            fundamental_outputs=[make_fundamental(alpha_score=70.0)],
            sentiment_outputs={"AAPL": make_sentiment(news=(0.4, 0.7))},
            regime_output=make_regime(),
        )[0]

        report = render_report(
            {
                "run_id": "sentiment-observability",
                "tickers": ["AAPL"],
                "combined_recommendations": [recommendation],
                "sentiment_outputs": {"AAPL": make_sentiment(news=(0.4, 0.7))},
                "ingestion_status": {
                    "AAPL": {
                        "status": "loaded",
                        "count": 1,
                        "attempted_lookbacks": [7],
                        "source_status": {
                            "fmp": {"status": "unavailable", "reason": "missing API key"}
                        },
                    }
                },
            }
        )

        self.assertIn("Explanation fallback detail", report)
        self.assertIn("ollama offline", report)
        self.assertIn("N/A (no transcript)", report)
        self.assertIn("fmp=unavailable (missing API key)", report)


if __name__ == "__main__":
    unittest.main()
