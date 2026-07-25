"""LangGraph node wrapper for market regime classification."""

from __future__ import annotations

from investment_research.orchestration.regime.engine import RegimeClassifierEngine
from investment_research.orchestration.regime.schemas import RegimeNodeOutput
from investment_research.orchestration.state import StockOrchestratorState


def _copy_errors(state: StockOrchestratorState) -> dict[str, list[str]]:
    return {ticker: list(messages) for ticker, messages in state.get("errors", {}).items()}


def _fallback_output(message: str) -> RegimeNodeOutput:
    return RegimeNodeOutput(
        equity_trend_regime="UNKNOWN",
        volatility_regime="UNKNOWN",
        rate_regime="UNKNOWN",
        macro_growth_regime="UNKNOWN",
        overall_regime="UNKNOWN",
        confidence=0.0,
        drivers=[],
        features_used={},
        diagnostics=[f"regime_node: fallback output after error: {message}"],
    )


def regime_node(state: StockOrchestratorState) -> StockOrchestratorState:
    """Run the market-level regime classifier and attach its output to state."""

    diagnostics = list(state.get("diagnostics", []))
    errors = _copy_errors(state)
    if state.get("replay_mode") and state.get("precomputed_regime_output") is not None:
        output = state["precomputed_regime_output"]
        diagnostics.append("regime_node: replayed precomputed output")
        next_state: StockOrchestratorState = dict(state)
        next_state["regime_output"] = output
        next_state["diagnostics"] = diagnostics
        next_state["errors"] = errors
        return next_state

    engine = state.get("regime_engine") or RegimeClassifierEngine()

    try:
        output = engine.run(
            as_of_date=state.get("as_of_date"),
            market=state.get("market", "US"),
            features=state.get("regime_features"),
            price_frame=state.get("regime_price_frame"),
            vix_frame=state.get("regime_vix_frame"),
            macro_frame=state.get("regime_macro_frame"),
            fetch_live=state.get("fetch_live_regime_features", False),
        )
    except Exception as exc:
        errors.setdefault("__regime__", []).append(f"regime_node: {exc}")
        output = _fallback_output(str(exc))

    diagnostics.append(
        f"regime_node: overall={output.overall_regime}, "
        f"equity={output.equity_trend_regime}, "
        f"vol={output.volatility_regime}"
    )

    next_state: StockOrchestratorState = dict(state)
    next_state["regime_output"] = output
    next_state["diagnostics"] = diagnostics
    next_state["errors"] = errors
    return next_state
