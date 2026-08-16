"""Shared helpers for the graph node wrappers.

Every node returns a *new* state rather than mutating the one it received, and
every node must carry forward the per-ticker error ledger it was handed. Five
nodes had byte-identical private copies of that carry-forward; one definition
makes the contract visible and keeps per-ticker failure isolation (invariant
N10) from drifting between nodes.
"""

from __future__ import annotations

from investment_research.pipeline.state import StockOrchestratorState


def copy_errors(state: StockOrchestratorState) -> dict[str, list[str]]:
    """Return a deep-enough copy of the per-ticker error ledger.

    The inner lists are copied so a node appending its own failure can never
    reach back into the caller's state.
    """

    return {ticker: list(messages) for ticker, messages in state.get("errors", {}).items()}
