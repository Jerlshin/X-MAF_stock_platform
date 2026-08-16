"""Combiner engine for final recommendation output."""

from __future__ import annotations

import json
from typing import Any, Callable

from investment_research.contracts.narration import ExplanationClient
from investment_research.scoring.rules import CombinationDecision, combine_signals
from investment_research.contracts.scoring import CombinedRecommendation
from investment_research.scoring.label_policy import LabelPolicyStore


SYSTEM_PROMPT = (
    "You explain stock-research recommendations in simple language for ordinary investors. "
    "Use only the provided facts. Do not invent forecasts, prices, financial data, or news. "
    "Avoid jargon where possible; if you use a market term, explain it in plain words. "
    "Make the reasoning easy to follow step by step so the user can review the decision calmly. "
    "Do not tell the user that a stock is guaranteed to rise or fall."
)


def _join_points(points: list[str], fallback: str, limit: int = 3) -> str:
    selected = [point.rstrip(".") for point in points[:limit] if point]
    if not selected:
        return fallback
    return "; ".join(selected) + "."


def _sentiment_text(decision: CombinationDecision) -> str:
    if decision.sentiment_score is None:
        return "No sentiment score was available for this run"
    if decision.sentiment_score >= 0.35:
        return f"Sentiment was positive at {decision.sentiment_score:+.2f}"
    if decision.sentiment_score <= -0.35:
        return f"Sentiment was negative at {decision.sentiment_score:+.2f}"
    return f"Sentiment was close to neutral at {decision.sentiment_score:+.2f}"


def _market_text(decision: CombinationDecision) -> str:
    overall = decision.regime_context.get("overall", "UNKNOWN")
    volatility = decision.regime_context.get("volatility", "UNKNOWN")
    if overall == "RISK_OFF":
        base = "The market backdrop was cautious"
    elif overall == "RISK_ON":
        base = "The market backdrop was supportive"
    elif overall == "MIXED":
        base = "The market backdrop was mixed"
    else:
        base = "The market backdrop was unavailable"
    if volatility == "HIGH_VOL":
        return f"{base}, and volatility was high, meaning price swings may be larger than usual"
    if volatility == "LOW_VOL":
        return f"{base}, and volatility was low"
    if volatility == "NORMAL_VOL":
        return f"{base}, and volatility was normal"
    return base


def _plain_takeaway(decision: CombinationDecision) -> str:
    if decision.final_label == "STRONG BUY":
        return "This is one of the stronger names in the selected group, but the listed risks still need review."
    if decision.final_label == "BUY":
        return "This is a positive result, but it is not a risk-free decision."
    if decision.final_label == "WATCHLIST":
        return "This may be worth tracking, but the current facts do not support a confident buy."
    if decision.final_label == "HOLD":
        return "This does not look strong enough for a fresh positive call right now."
    return "This is not a priority candidate based on the current combined evidence."


def _horizon_label(horizon: str) -> str:
    return {
        "long_term": "long-term investing",
        "short_term": "short-term trading",
        "intraday": "intraday trading",
    }.get(horizon, horizon.replace("_", " "))


def _deterministic_explanation(decision: CombinationDecision) -> str:
    helpful = _join_points(decision.modifiers, "No extra positive modifier was recorded.")
    risks = _join_points(decision.risk_warnings, "No major combined risk warning was triggered.")
    adjustment = f"{_sentiment_text(decision)}. {_market_text(decision)}."
    return "\n".join(
        [
            f"Result: {decision.ticker} is rated {decision.final_label}.",
            f"Investment horizon: This explanation is for {_horizon_label(decision.investment_horizon)}.",
            (
                f"Step 1 - Business score: The starting label was {decision.base_label} "
                f"because the fundamental score was {decision.alpha_score:.1f}/100."
            ),
            (
                f"Step 2 - Adjustments: {adjustment} After these adjustments, "
                f"the combined score is {decision.combined_score:.1f}/100 with "
                f"{decision.confidence_assessment.label} analysis confidence "
                f"(E={decision.confidence_assessment.evidence_sufficiency:.2f}, "
                f"A={decision.confidence_assessment.signal_agreement:.2f})."
            ),
            f"Helpful facts: {helpful}",
            f"Main risks: {risks}",
            f"Plain takeaway: {_plain_takeaway(decision)}",
        ]
    )


def _prompt_payload(decision: CombinationDecision) -> str:
    payload = {
        "ticker": decision.ticker,
        "investment_horizon": decision.investment_horizon,
        "base_label": decision.base_label,
        "final_label": decision.final_label,
        "alpha_score": round(decision.alpha_score, 2),
        "combined_score": round(decision.combined_score, 2),
        "base_confidence": decision.base_confidence,
        "adjusted_confidence": decision.adjusted_confidence,
        "confidence_assessment": decision.confidence_assessment.model_dump(mode="json"),
        "raw_label": decision.raw_label,
        "published_label": decision.published_label,
        "label_policy_reason": decision.label_policy_reason,
        "sentiment_score": None if decision.sentiment_score is None else round(decision.sentiment_score, 3),
        "sentiment_conviction": (
            None if decision.sentiment_conviction is None else round(decision.sentiment_conviction, 3)
        ),
        "confidence_components": decision.confidence_components,
        "regime_context": decision.regime_context,
        "ownership_context": decision.ownership_context,
        "modifiers": decision.modifiers,
        "risk_warnings": decision.risk_warnings,
    }
    return (
        "Create a factual, constructive explanation for this combined recommendation. "
        "Use simple language and this exact section order:\n"
        "Result: one short sentence with the ticker and final label.\n"
        "Investment horizon: explain whether this is long-term, short-term, or intraday.\n"
        "Step 1 - Business score: explain the starting label and alpha score.\n"
        "Step 2 - Adjustments: explain sentiment and market/regime changes in plain words.\n"
        "Helpful facts: list the main supporting facts from modifiers only.\n"
        "Main risks: list the main risk facts from risk_warnings only.\n"
        "Plain takeaway: one practical review sentence based only on the final label and confidence.\n"
        "Keep each section short. Avoid dense finance wording. Use only this JSON payload:\n"
        f"{json.dumps(payload, sort_keys=True)}"
    )


class CombinerEngine:
    """Combine fundamental, sentiment, and regime outputs into final recommendations."""

    def __init__(
        self,
        *,
        enable_llm_explanations: bool = False,
        explanation_client: ExplanationClient | None = None,
        ollama_model: str | None = None,
        client_factory: Callable[[str | None], ExplanationClient] | None = None,
    ) -> None:
        self.enable_llm_explanations = enable_llm_explanations
        self.explanation_client = explanation_client
        # Scoring may not import a concrete LLM client: that would place a
        # network-capable module on the scoring path. The pipeline injects the
        # factory (and the resolved model name) instead.
        self._client_factory = client_factory
        self.ollama_model = ollama_model

    def _resolve_explanation_client(self) -> ExplanationClient:
        if self.explanation_client is not None:
            return self.explanation_client
        if self._client_factory is None:
            raise RuntimeError(
                "no explanation client or client_factory was provided; "
                "the caller must inject one to enable LLM explanations"
            )
        return self._client_factory(self.ollama_model)

    def _explain(self, decision: CombinationDecision) -> tuple[str, str, str | None, list[str]]:
        if not self.enable_llm_explanations:
            return _deterministic_explanation(decision), "deterministic", None, []
        try:
            client = self._resolve_explanation_client()
            text = client.generate(SYSTEM_PROMPT, _prompt_payload(decision))
            model = getattr(client, "model", self.ollama_model)
            return text, "ollama", model, []
        except Exception as exc:
            reason = " ".join(str(exc).split())[:240]
            return (
                _deterministic_explanation(decision),
                "fallback",
                self.ollama_model,
                [
                    "combiner_llm_fallback: "
                    f"model={self.ollama_model},reason={type(exc).__name__}: {reason}"
                ],
            )

    def run(
        self,
        *,
        fundamental_outputs: list[Any],
        sentiment_outputs: dict[str, Any] | None = None,
        regime_output: Any | None = None,
        ownership_outputs: dict[str, Any] | None = None,
        investment_horizon: str | None = None,
        evidence_context: dict[str, Any] | None = None,
        as_of_date: str = "",
        evidence_digests: dict[str, str] | None = None,
        component_hashes: dict[str, dict[str, str]] | None = None,
        label_policy_store: LabelPolicyStore | None = None,
        enable_label_stability: bool = False,
        material_events: dict[str, str] | None = None,
        replay_published_labels: dict[str, str] | None = None,
        replay_label_policy_reasons: dict[str, str] | None = None,
        replay_explanations: dict[str, dict[str, Any]] | None = None,
    ) -> list[CombinedRecommendation]:
        sentiment_by_ticker = sentiment_outputs or {}
        ownership_by_ticker = ownership_outputs or {}
        recommendations: list[CombinedRecommendation] = []
        digests = evidence_digests or {}
        hashes = component_hashes or {}
        events = material_events or {}
        replay_labels = replay_published_labels or {}
        replay_reasons = replay_label_policy_reasons or {}
        fixed_explanations = replay_explanations or {}
        for fundamental_output in fundamental_outputs:
            ticker = str(getattr(fundamental_output, "ticker", "UNKNOWN"))
            decision = combine_signals(
                fundamental_output,
                sentiment_by_ticker.get(ticker),
                regime_output,
                ownership_by_ticker.get(ticker),
                investment_horizon=investment_horizon,
                evidence_context=evidence_context,
            )
            decision.evidence_digest = str(digests.get(ticker, ""))
            if ticker in replay_labels:
                decision.published_label = str(replay_labels[ticker])
                decision.final_label = decision.published_label
                decision.label_policy_reason = str(
                    replay_reasons.get(ticker)
                    or "Published label restored from replay manifest."
                )
            elif (
                enable_label_stability
                and decision.investment_horizon == "long_term"
                and label_policy_store is not None
                and decision.evidence_digest
            ):
                policy_result = label_policy_store.apply(
                    ticker=ticker,
                    horizon=decision.investment_horizon,
                    observation_date=str(as_of_date)[:10],
                    evidence_digest=decision.evidence_digest,
                    raw_score=decision.raw_score,
                    raw_label=decision.raw_label,
                    component_hashes=dict(hashes.get(ticker, {})),
                    contributions=decision.score_contributions,
                    material_event=events.get(ticker),
                )
                decision.published_label = policy_result.published_label
                decision.final_label = policy_result.published_label
                decision.label_policy_reason = policy_result.reason
                decision.run_diff = policy_result.run_diff

            if ticker in fixed_explanations:
                fixed = fixed_explanations[ticker]
                explanation = str(fixed.get("text") or "")
                source = str(fixed.get("source") or "deterministic")
                model = fixed.get("model")
                explanation_diagnostics = []
            else:
                explanation, source, model, explanation_diagnostics = self._explain(decision)
            recommendations.append(
                CombinedRecommendation(
                    ticker=decision.ticker,
                    base_label=decision.base_label,
                    final_label=decision.final_label,
                    alpha_score=decision.alpha_score,
                    raw_score=decision.raw_score,
                    combined_score=decision.combined_score,
                    raw_label=decision.raw_label,
                    published_label=decision.published_label,
                    base_confidence=decision.base_confidence,
                    adjusted_confidence=decision.adjusted_confidence,
                    confidence_assessment=decision.confidence_assessment,
                    sentiment_score=decision.sentiment_score,
                    sentiment_conviction=decision.sentiment_conviction,
                    investment_horizon=decision.investment_horizon,
                    regime_overall=decision.regime_overall,
                    regime_context=decision.regime_context,
                    confidence_components=decision.confidence_components,
                    score_contributions=decision.score_contributions,
                    boundary_distances=decision.boundary_distances,
                    near_boundary=decision.near_boundary,
                    label_policy_reason=decision.label_policy_reason,
                    evidence_digest=decision.evidence_digest,
                    run_diff=decision.run_diff,
                    ownership_context=decision.ownership_context,
                    modifiers=decision.modifiers,
                    risk_warnings=decision.risk_warnings,
                    explanation=explanation,
                    explanation_source=source,
                    explanation_model=model,
                    diagnostics=[*decision.diagnostics, *explanation_diagnostics],
                )
            )
        return sorted(recommendations, key=lambda item: item.combined_score, reverse=True)
