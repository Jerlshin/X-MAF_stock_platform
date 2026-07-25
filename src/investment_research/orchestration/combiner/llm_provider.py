"""Ollama-backed explanation generation for combined recommendations."""

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol


DEFAULT_OLLAMA_MODEL = "llama3.1"
DEFAULT_OLLAMA_TIMEOUT_SECONDS = 30.0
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

    # A supplied inventory is already an explicit, deterministic selection
    # context (notably in tests and health checks). Environment defaults apply
    # only when the caller did not provide that inventory.
    environment_model = None
    if available_models is None:
        environment_model = os.getenv("COMBINER_OLLAMA_MODEL") or os.getenv("OLLAMA_MODEL") or os.getenv("LLM_MODEL")
    explicit = requested_model or environment_model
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
    temperature: float = 0.0
    seed: int = 17
    top_p: float = 1.0
    max_tokens: int = 260
    timeout_seconds: float = DEFAULT_OLLAMA_TIMEOUT_SECONDS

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
            "seed": self.seed,
            "top_p": self.top_p,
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
        except TimeoutError as exc:
            raise RuntimeError(
                f"Ollama request timed out after {self.timeout_seconds:g} seconds"
            ) from exc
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


def _positive_float_env(name: str, default: float) -> float:
    raw_value = os.getenv(name)
    if raw_value is None or not raw_value.strip():
        return default
    try:
        value = float(raw_value)
    except ValueError:
        return default
    return value if math.isfinite(value) and value > 0 else default


def build_default_ollama_client(model: str | None = None) -> OllamaExplanationClient:
    """Create the default local Ollama client without reading env files."""

    return OllamaExplanationClient(
        model=choose_ollama_model(requested_model=model),
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
        timeout_seconds=_positive_float_env(
            "COMBINER_OLLAMA_TIMEOUT_SECONDS",
            DEFAULT_OLLAMA_TIMEOUT_SECONDS,
        ),
    )
