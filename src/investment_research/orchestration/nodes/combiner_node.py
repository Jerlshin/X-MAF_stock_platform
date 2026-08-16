"""LangGraph node wrapper for final signal combination."""

from __future__ import annotations

from investment_research.analysis.narration.combiner_client import (
    build_default_ollama_client,
    choose_ollama_model,
)
from investment_research.scoring.engine import CombinerEngine
from investment_research.scoring.label_policy import LabelPolicyStore
from investment_research.orchestration.run_manifest import (
    component_hashes_for_ticker,
    content_digest,
)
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
        # The pipeline supplies the concrete narration client; the scoring
        # layer only knows the protocol. Model selection is environment-driven,
        # so it is resolved here rather than inside the scoring engine.
        engine = CombinerEngine(
            enable_llm_explanations=bool(state.get("enable_combiner_llm_explanations", True)),
            explanation_client=state.get("combiner_explanation_client"),
            ollama_model=choose_ollama_model(
                requested_model=state.get("combiner_ollama_model")
            ),
            client_factory=lambda model: build_default_ollama_client(model=model),
        )

    try:
        component_hashes = dict(state.get("component_hashes", {}))
        for ticker in state.get("tickers", []):
            component_hashes.setdefault(
                ticker,
                component_hashes_for_ticker(state, ticker),
            )
        evidence_digests = dict(state.get("evidence_digests", {}))
        for ticker, hashes in component_hashes.items():
            evidence_digests.setdefault(ticker, content_digest(hashes))
        label_store = state.get("label_policy_store")
        if state.get("enable_label_stability") and label_store is None:
            label_store = LabelPolicyStore()
        fundamental_outputs = list(state.get("fundamental_outputs", []))
        eligible_outputs = []
        for output in fundamental_outputs:
            status = str(getattr(output, "eligibility_status", "") or "").upper()
            if status == "ELIGIBLE":
                eligible_outputs.append(output)
                continue
            ticker = str(getattr(output, "ticker", "UNKNOWN"))
            reasons = list(getattr(output, "red_flags", []) or [])
            detail = "; ".join(str(item) for item in reasons if str(item).strip())
            errors.setdefault(ticker, []).append(
                f"eligibility: {status or 'UNAVAILABLE'}"
                + (f" - {detail}" if detail else "")
            )
        outputs = engine.run(
            fundamental_outputs=eligible_outputs,
            sentiment_outputs=state.get("sentiment_outputs", {}),
            regime_output=state.get("regime_output"),
            ownership_outputs=state.get("ownership_overlays", {}),
            investment_horizon=state.get("horizon", "short_term"),
            evidence_context=state.get("recommendation_evidence_context"),
            as_of_date=state.get("as_of_date", ""),
            evidence_digests=evidence_digests,
            component_hashes=component_hashes,
            label_policy_store=label_store,
            enable_label_stability=bool(state.get("enable_label_stability", False)),
            material_events=state.get("material_events"),
            replay_published_labels=state.get("replay_published_labels"),
            replay_label_policy_reasons=state.get("replay_label_policy_reasons"),
            replay_explanations=state.get("replay_explanations"),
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
    if "component_hashes" in locals():
        next_state["component_hashes"] = component_hashes
        next_state["evidence_digests"] = evidence_digests
    next_state["diagnostics"] = diagnostics
    next_state["errors"] = errors
    return next_state
