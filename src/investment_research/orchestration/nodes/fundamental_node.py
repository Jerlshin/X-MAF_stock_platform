"""LangGraph node wrapper for the fundamental agent."""

from __future__ import annotations

from typing import List

from investment_research.analysis.fundamental.runner import run_fundamental_agent
from investment_research.analysis.fundamental.peer_universe import merge_snapshot_universe
from investment_research.contracts.fundamentals import FundamentalSnapshot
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

    if state.get("replay_mode") and "precomputed_fundamental_outputs" in state:
        next_state: StockOrchestratorState = dict(state)
        outputs = list(state.get("precomputed_fundamental_outputs", []))
        diagnostics = list(state.get("diagnostics", []))
        diagnostics.append(
            f"fundamental_node: replayed {len(outputs)} precomputed outputs"
        )
        next_state["fundamental_outputs"] = outputs
        next_state["diagnostics"] = diagnostics
        return next_state

    snapshots = list(state.get("fundamental_snapshots", []))
    peer_snapshots = list(state.get("fundamental_peer_snapshots", []))
    diagnostics: List[str] = list(state.get("diagnostics", []))
    errors = _copy_errors(state)
    valid_snapshots = _validate_snapshots(snapshots, errors)
    valid_peers = _validate_snapshots(peer_snapshots, errors)
    scoring_universe = merge_snapshot_universe(valid_snapshots, valid_peers)

    outputs = []
    if valid_snapshots:
        try:
            universe_outputs = run_fundamental_agent(
                scoring_universe,
                model_feature_frame=state.get("model_feature_frame"),
                market=state.get("market", "US"),
            )
            requested = {snapshot.ticker for snapshot in valid_snapshots}
            outputs = [
                output
                for output in universe_outputs
                if getattr(output, "ticker", None) is None
                or getattr(output, "ticker", None) in requested
            ]
        except Exception as exc:
            errors.setdefault("__graph__", []).append(f"fundamental_node: {exc}")

    diagnostics.append(f"fundamental_node: scored {len(outputs)}/{len(snapshots)} tickers")
    diagnostics.append(
        f"fundamental_universe: {len(scoring_universe)} stocks "
        f"({len(valid_snapshots)} requested + {len(valid_peers)} cached peers)"
    )
    for output in outputs:
        if getattr(output, "ticker", None) is None:
            continue
        diagnostics.append(
            f"fundamental_peer:{output.ticker}="
            f"{output.peer_group_type}:{output.peer_group_label},n={output.peer_count}"
        )

    next_state: StockOrchestratorState = dict(state)
    next_state["fundamental_outputs"] = outputs
    next_state["diagnostics"] = diagnostics
    next_state["errors"] = errors
    return next_state
