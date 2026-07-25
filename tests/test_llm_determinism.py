import unittest
from unittest.mock import Mock, patch

from investment_research.orchestration.combiner.llm_provider import (
    OllamaExplanationClient,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.cascade import (
    tier2_llm,
)


class LLMDeterminismTests(unittest.TestCase):
    def test_tier2_ollama_payload_is_pinned(self):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"response": '{"score": 0}'}
        response.raise_for_status.return_value = None

        with (
            patch.object(tier2_llm, "_IS_OLLAMA", True),
            patch.object(tier2_llm, "_cached_verdict", return_value=None),
            patch.object(tier2_llm, "_store_verdict") as store,
            patch.object(tier2_llm.requests, "post", return_value=response) as post,
        ):
            result = tier2_llm._call_llm("fixture prompt", 1.0)

        self.assertEqual(result, '{"score": 0}')
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["options"]["temperature"], 0.0)
        self.assertEqual(payload["options"]["seed"], 17)
        self.assertEqual(payload["options"]["top_k"], 1)
        self.assertIn("num_ctx", payload["options"])
        store.assert_called_once()

    def test_combiner_client_defaults_are_deterministic(self):
        client = OllamaExplanationClient()
        self.assertEqual(client.temperature, 0.0)
        self.assertEqual(client.seed, 17)
        self.assertEqual(client.top_p, 1.0)


if __name__ == "__main__":
    unittest.main()
