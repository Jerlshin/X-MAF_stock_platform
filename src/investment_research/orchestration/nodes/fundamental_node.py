"""LangGraph node wrapper for the fundamental agent."""

from __future__ import annotations

from typing import List

from investment_research.agents.fundamental.runner import run_fundamental_agent
from investment_research.data.fundamental.schemas import FundamentalSnapshot
from investment_research.orchestration.state import StockOrchestratorState


def _copy_errors(state: StockOrchestratorState) -> dict[str, list[str]]:
    return {ticker: list(messages) for ticker, messages in state.get("errors", {}).items()}


def _validate_snapshots(
    snapshots: list[object],
    errors: dict[str, list[str]],
) -> list[FundamentalSnapshot]:
    valid: list[FundamentalSnapshot] = []
    for index, snapshot in enumerate(snapshots):
        ticker = getattr(snapshot, "ticker", f"snapshot_{index}")
        if not isinstance(snapshot, FundamentalSnapshot):
            errors.setdefault(str(ticker), []).append("fundamental_node: invalid FundamentalSnapshot object")
            continue
        valid.append(snapshot)
    return valid


def fundamental_node(state: StockOrchestratorState) -> StockOrchestratorState:
    """
    Run the fundamental agent once for the full universe.

    The fundamental agent computes peer-relative scores, so this wrapper must not
    score one ticker at a time.
    """

    snapshots = list(state.get("fundamental_snapshots", []))
    diagnostics: List[str] = list(state.get("diagnostics", []))
    errors = _copy_errors(state)
    valid_snapshots = _validate_snapshots(snapshots, errors)

    outputs = []
    if valid_snapshots:
        try:
            outputs = run_fundamental_agent(
                valid_snapshots,
                model_feature_frame=state.get("model_feature_frame"),
                market=state.get("market", "US"),
            )
        except Exception as exc:
            errors.setdefault("__graph__", []).append(f"fundamental_node: {exc}")

    diagnostics.append(f"fundamental_node: scored {len(outputs)}/{len(snapshots)} tickers")

    next_state: StockOrchestratorState = dict(state)
    next_state["fundamental_outputs"] = outputs
    next_state["diagnostics"] = diagnostics
    next_state["errors"] = errors
    return next_state
