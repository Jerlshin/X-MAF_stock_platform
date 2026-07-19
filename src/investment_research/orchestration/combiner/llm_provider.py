"""Ollama-backed explanation generation for combined recommendations."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol


DEFAULT_OLLAMA_MODEL = "llama3.1"
PREFERRED_OLLAMA_MODELS = (
    "llama3.1:8b",
    "llama3.1",
    "qwen2.5:7b",
    "qwen2.5",
    "mistral-nemo",
    "gemma2:9b",
    "phi4-mini",
)


class ExplanationClient(Protocol):
    model: str

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Return generated text."""


def choose_ollama_model(available_models: list[str] | None = None, requested_model: str | None = None) -> str:
    """Pick an Ollama model for concise factual explanation text."""

    explicit = requested_model or os.getenv("COMBINER_OLLAMA_MODEL") or os.getenv("OLLAMA_MODEL") or os.getenv("LLM_MODEL")
    if explicit:
        return explicit
    if not available_models:
        return DEFAULT_OLLAMA_MODEL

    available_by_lower = {model.lower(): model for model in available_models}
    for preferred in PREFERRED_OLLAMA_MODELS:
        if preferred.lower() in available_by_lower:
            return available_by_lower[preferred.lower()]
    return available_models[0]


@dataclass
class OllamaExplanationClient:
    """Small OpenAI-compatible client for local Ollama chat completions."""

    model: str = DEFAULT_OLLAMA_MODEL
    base_url: str = "http://localhost:11434/v1"
    temperature: float = 0.15
    max_tokens: int = 260
    timeout_seconds: float = 12.0

    def _api_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/chat/completions"

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        request = urllib.request.Request(
            self._api_url(),
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": "Bearer ollama",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Ollama request failed: {exc.code} {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Ollama request failed: {exc}") from exc

        choices = response_payload.get("choices") or []
        if not choices:
            raise RuntimeError("Ollama response did not include choices.")
        content = str(choices[0].get("message", {}).get("content", "")).strip()
        if not content:
            raise RuntimeError("Ollama response was empty.")
        return content


def build_default_ollama_client(model: str | None = None) -> OllamaExplanationClient:
    """Create the default local Ollama client without reading env files."""

    return OllamaExplanationClient(
        model=choose_ollama_model(requested_model=model),
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
    )
