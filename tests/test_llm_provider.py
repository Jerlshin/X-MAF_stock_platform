import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from investment_research.agents.fundamental.llm_provider import (
    AnthropicTextClient,
    OpenAICompatibleTextClient,
    build_text_client,
    get_llm_provider,
    load_env_file,
    resolve_llm_model,
)


class LLMProviderTests(unittest.TestCase):
    def test_load_env_file_reads_simple_key_values_without_overriding(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "LLM_PROVIDER=anthropic",
                        "ANTHROPIC_MODEL='claude-test'",
                        "EXISTING=value_from_file",
                    ]
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"EXISTING": "already_set"}, clear=True):
                loaded = load_env_file(env_path)

                self.assertTrue(loaded)
                self.assertEqual(os.environ["LLM_PROVIDER"], "anthropic")
                self.assertEqual(os.environ["ANTHROPIC_MODEL"], "claude-test")
                self.assertEqual(os.environ["EXISTING"], "already_set")

    def test_resolve_model_uses_provider_specific_env(self):
        with patch.dict(
            os.environ,
            {"LLM_PROVIDER": "ollama", "OLLAMA_MODEL": "llama-local"},
            clear=True,
        ):
            self.assertEqual(get_llm_provider(), "ollama")
            self.assertEqual(resolve_llm_model(), "llama-local")

        with patch.dict(
            os.environ,
            {"LLM_PROVIDER": "anthropic", "ANTHROPIC_MODEL": "claude-local"},
            clear=True,
        ):
            self.assertEqual(get_llm_provider(), "anthropic")
            self.assertEqual(resolve_llm_model(), "claude-local")

    def test_build_text_client_supports_openai_ollama_and_anthropic(self):
        with patch.dict(
            os.environ,
            {"LLM_PROVIDER": "openai", "OPENAI_API_KEY": "test-key", "OPENAI_MODEL": "gpt-test"},
            clear=True,
        ):
            client = build_text_client()
            self.assertIsInstance(client, OpenAICompatibleTextClient)
            self.assertEqual(client.model, "gpt-test")
            self.assertEqual(client.base_url, "https://api.openai.com/v1")

        with patch.dict(
            os.environ,
            {"LLM_PROVIDER": "ollama", "OLLAMA_MODEL": "llama3.1"},
            clear=True,
        ):
            client = build_text_client()
            self.assertIsInstance(client, OpenAICompatibleTextClient)
            self.assertEqual(client.api_key, "ollama")
            self.assertEqual(client.base_url, "http://localhost:11434/v1")

        with patch.dict(
            os.environ,
            {
                "LLM_PROVIDER": "anthropic",
                "ANTHROPIC_API_KEY": "test-key",
                "ANTHROPIC_MODEL": "claude-test",
            },
            clear=True,
        ):
            client = build_text_client()
            self.assertIsInstance(client, AnthropicTextClient)
            self.assertEqual(client.model, "claude-test")

    def test_build_text_client_requires_provider_api_keys(self):
        with patch.dict(os.environ, {"LLM_PROVIDER": "openai"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "OPENAI_API_KEY"):
                build_text_client()

        with patch.dict(os.environ, {"LLM_PROVIDER": "anthropic"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "ANTHROPIC_API_KEY"):
                build_text_client()


if __name__ == "__main__":
    unittest.main()
