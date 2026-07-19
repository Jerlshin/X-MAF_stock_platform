"""Optional LLM-backed explanation layer for fundamental agent outputs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Iterable, Protocol

from investment_research.data.fundamental.schemas import FundamentalAgentOutput
from investment_research.agents.fundamental.llm_provider import (
    ChatTextClient,
    build_text_client,
)


DEFAULT_EXPLANATION_PROMPT = (
    "Write a concise stock-research explanation using only the supplied JSON. "
    "Separate observed fundamentals from model ranking signals. Do not invent "
    "facts, prices, targets, ratings, or guarantees. Mention that model signals "
    "are historical/ranking evidence rather than factual forecasts when relevant."
)


class TextExplanationClient(Protocol):
    """Minimal interface for a text-generation client."""

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Return a generated explanation."""


def _compact_json(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def build_explanation_payload(output: FundamentalAgentOutput) -> dict:
    """Build the bounded factual payload sent to an LLM."""
    return {
        "ticker": output.ticker,
        "market": output.market,
        "as_of_date": output.as_of_date,
        "fiscal_period_end": output.fiscal_period_end,
        "eligibility_status": output.eligibility_status,
        "data_quality_score": output.data_quality_score,
        "alpha_score": output.alpha_score,
        "confidence": output.confidence,
        "dimension_scores": {
            "quality": output.raw_quality_score,
            "growth": output.raw_growth_score,
            "safety": output.raw_safety_score,
            "valuation": output.raw_valuation_score,
        },
        "top_drivers": output.top_drivers,
        "red_flags": output.red_flags,
        "key_metrics": output.key_metrics,
        "evidence": output.evidence,
        "model_signal": output.model_signal(),
        "deterministic_narrative": output.to_narrative(),
    }


def build_explanation_user_prompt(output: FundamentalAgentOutput) -> str:
    """Create a stable prompt from one agent output."""
    payload = build_explanation_payload(output)
    return (
        "Create the final explanation for this candidate. Keep it under 180 words. "
        "Use plain language and include uncertainty where the payload indicates it.\n\n"
        f"Agent payload JSON:\n{_compact_json(payload)}"
    )


@dataclass
class LLMExplanationService:
    """Generate final prose explanations from structured agent outputs."""

    client: TextExplanationClient
    system_prompt: str = DEFAULT_EXPLANATION_PROMPT

    def explain(self, output: FundamentalAgentOutput) -> str:
        return self.client.generate(
            system_prompt=self.system_prompt,
            user_prompt=build_explanation_user_prompt(output),
        ).strip()


def build_env_llm_explanation_service(
    requested_model: str | None = None,
    env_var: str | None = None,
    temperature: float = 0.2,
    max_tokens: int | None = 450,
) -> LLMExplanationService:
    """Build an explanation service from LLM_PROVIDER and provider env vars."""
    client: ChatTextClient = build_text_client(
        requested_model=requested_model,
        env_var=env_var,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    return LLMExplanationService(client=client)


def attach_llm_explanations(
    outputs: Iterable[FundamentalAgentOutput],
    explanation_service: LLMExplanationService,
    limit: int | None = None,
) -> list[FundamentalAgentOutput]:
    """Attach generated explanations to outputs in-place and return a list."""
    materialized = list(outputs)
    max_items = len(materialized) if limit is None else max(0, min(int(limit), len(materialized)))
    for output in materialized[:max_items]:
        output.llm_explanation = explanation_service.explain(output)
    return materialized
