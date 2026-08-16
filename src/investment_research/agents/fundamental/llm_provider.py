"""Environment-driven LLM provider selection for agent explanations."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Protocol

from investment_research.platform.paths import WORKTREE_ROOT

PROJECT_ROOT = WORKTREE_ROOT
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
SUPPORTED_LLM_PROVIDERS = {"openai", "ollama", "anthropic"}
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_OLLAMA_MODEL = "llama3.1"
DEFAULT_ANTHROPIC_MODEL = "claude-3-5-haiku-latest"
DEFAULT_TEMPERATURE = 0.2
DEFAULT_MAX_TOKENS = 450


class ChatTextClient(Protocol):
    """Provider-agnostic text generation interface."""

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Return generated text."""


def load_env_file(path: str | Path = DEFAULT_ENV_PATH, override: bool = False) -> bool:
    """Load simple KEY=VALUE pairs from a .env file without a dependency."""
    env_path = Path(path)
    try:
        if not env_path.exists():
            return False
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip().strip("\"'")
        if override or key not in os.environ:
            os.environ[key] = value
    return True


# NOTE: this module deliberately does NOT call load_env_file() at import time.
# Doing so mutated os.environ from a .env on disk during *any* import of this
# package, silently overriding a library caller that manages its own
# environment — the exact behaviour the README says is supported. Dotenv
# loading belongs to executable entry points, which call
# platform.environment.load_project_environment(); this helper remains for
# callers that want to load a specific file explicitly.


def get_llm_provider() -> str:
    """Return the selected provider from LLM_PROVIDER."""
    provider = (os.getenv("LLM_PROVIDER") or "openai").strip().lower()
    if provider not in SUPPORTED_LLM_PROVIDERS:
        raise ValueError(
            f"Unsupported LLM_PROVIDER={provider!r}. "
            "Use 'openai', 'ollama', or 'anthropic'."
        )
    return provider


def resolve_llm_model(
    requested_model: Optional[str] = None,
    env_var: Optional[str] = None,
    default_openai_model: str = DEFAULT_OPENAI_MODEL,
    default_ollama_model: str = DEFAULT_OLLAMA_MODEL,
    default_anthropic_model: str = DEFAULT_ANTHROPIC_MODEL,
) -> str:
    """Resolve the model name with provider-specific environment fallbacks."""
    provider = get_llm_provider()
    explicit_env_value = os.getenv(env_var or "") if env_var else None

    if provider == "ollama":
        return (
            requested_model
            or explicit_env_value
            or os.getenv("OLLAMA_MODEL")
            or os.getenv("LLM_MODEL")
            or default_ollama_model
        )
    if provider == "anthropic":
        return (
            requested_model
            or explicit_env_value
            or os.getenv("ANTHROPIC_MODEL")
            or os.getenv("LLM_MODEL")
            or default_anthropic_model
        )
    return (
        requested_model
        or explicit_env_value
        or os.getenv("OPENAI_MODEL")
        or os.getenv("LLM_MODEL")
        or default_openai_model
    )


def _read_json_response(request: urllib.request.Request, timeout_seconds: float) -> dict:
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LLM request failed: {exc.code} {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"LLM request failed: {exc}") from exc


@dataclass
class OpenAICompatibleTextClient:
    """Chat-completions client for OpenAI and Ollama's OpenAI-compatible API."""

    api_key: str
    model: str
    base_url: str = "https://api.openai.com/v1"
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: Optional[int] = DEFAULT_MAX_TOKENS
    timeout_seconds: float = 30.0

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
        }
        if self.max_tokens is not None:
            payload["max_tokens"] = int(self.max_tokens)

        request = urllib.request.Request(
            self._api_url(),
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        response_payload = _read_json_response(request, timeout_seconds=self.timeout_seconds)
        choices = response_payload.get("choices") or []
        if not choices:
            raise RuntimeError("LLM response did not include choices.")
        content = str(choices[0].get("message", {}).get("content", "")).strip()
        if not content:
            raise RuntimeError("LLM response was empty.")
        return content


@dataclass
class AnthropicTextClient:
    """Anthropic Messages API client."""

    api_key: str
    model: str
    base_url: str = "https://api.anthropic.com/v1"
    anthropic_version: str = "2023-06-01"
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout_seconds: float = 30.0

    def _api_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/messages"

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        payload = {
            "model": self.model,
            "max_tokens": int(self.max_tokens),
            "temperature": self.temperature,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        request = urllib.request.Request(
            self._api_url(),
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": self.anthropic_version,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        response_payload = _read_json_response(request, timeout_seconds=self.timeout_seconds)
        parts = response_payload.get("content") or []
        text = "".join(str(part.get("text", "")) for part in parts if part.get("type") == "text").strip()
        if not text:
            raise RuntimeError("Anthropic response was empty.")
        return text


def build_text_client(
    requested_model: Optional[str] = None,
    env_var: Optional[str] = None,
    temperature: float = DEFAULT_TEMPERATURE,
    max_tokens: Optional[int] = DEFAULT_MAX_TOKENS,
    timeout_seconds: float = 30.0,
) -> ChatTextClient:
    """Build the selected provider client from environment variables."""
    provider = get_llm_provider()
    model = resolve_llm_model(requested_model=requested_model, env_var=env_var)

    if provider == "ollama":
        return OpenAICompatibleTextClient(
            api_key=os.getenv("OLLAMA_API_KEY", "ollama"),
            model=model,
            base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
        )
    if provider == "anthropic":
        api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is required when LLM_PROVIDER=anthropic.")
        return AnthropicTextClient(
            api_key=api_key,
            model=model,
            base_url=os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1"),
            anthropic_version=os.getenv("ANTHROPIC_VERSION", "2023-06-01"),
            temperature=temperature,
            max_tokens=int(max_tokens or DEFAULT_MAX_TOKENS),
            timeout_seconds=timeout_seconds,
        )

    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required when LLM_PROVIDER=openai.")
    return OpenAICompatibleTextClient(
        api_key=api_key,
        model=model,
        base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        temperature=temperature,
        max_tokens=max_tokens,
        timeout_seconds=timeout_seconds,
    )
