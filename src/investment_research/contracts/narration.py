"""Protocols for narration clients.

Narration turns a scored decision into prose. The *protocol* is a contract, so
the scoring layer can accept an injected client without importing a concrete
LLM implementation — which would put a network-capable module on the scoring
path and break the rule that scoring depends only on contracts and platform.
"""

from __future__ import annotations

from typing import Protocol


class ExplanationClient(Protocol):
    """Generates explanation text for a scored recommendation."""

    model: str

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Return generated text."""


__all__ = ["ExplanationClient"]
