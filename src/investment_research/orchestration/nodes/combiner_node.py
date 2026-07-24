"""LangGraph node wrapper for final signal combination."""

from __future__ import annotations

from investment_research.orchestration.combiner.engine import CombinerEngine
from investment_research.orchestration.state import StockOrchestratorState


def _copy_errors(state: StockOrchestratorState) -> dict[str, list[str]]:
    return {ticker: list(messages) for ticker, messages in state.get("errors", {}).items()}


def combiner_node(state: StockOrchestratorState) -> StockOrchestratorState:
    """Combine fundamental, sentiment, and regime signals into final recommendations."""

    diagnostics = list(state.get("diagnostics", []))
    errors = _copy_errors(state)
    outputs = []
    engine = state.get("combiner_engine")
    if engine is None:
        engine = CombinerEngine(
            enable_llm_explanations=bool(state.get("enable_combiner_llm_explanations", True)),
            explanation_client=state.get("combiner_explanation_client"),
            ollama_model=state.get("combiner_ollama_model"),
        )

    try:
        outputs = engine.run(
            fundamental_outputs=list(state.get("fundamental_outputs", [])),
            sentiment_outputs=state.get("sentiment_outputs", {}),
            regime_output=state.get("regime_output"),
            ownership_outputs=state.get("ownership_overlays", {}),
            investment_horizon=state.get("horizon", "short_term"),
            evidence_context=state.get("recommendation_evidence_context"),
        )
    except Exception as exc:
        errors.setdefault("__combiner__", []).append(f"combiner_node: {exc}")

    for recommendation in outputs:
        for item in getattr(recommendation, "diagnostics", []) or []:
            if str(item).startswith("combiner_llm"):
                diagnostics.append(f"combiner_node:{recommendation.ticker}:{item}")
    diagnostics.append(f"combiner_node: combined {len(outputs)}/{len(state.get('fundamental_outputs', []))} recommendations")

    next_state: StockOrchestratorState = dict(state)
    next_state["combined_recommendations"] = outputs
    next_state["diagnostics"] = diagnostics
    next_state["errors"] = errors
    return next_state
