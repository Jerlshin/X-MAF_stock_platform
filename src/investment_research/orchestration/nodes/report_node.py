"""Graph node for rendering a peer-review report."""

from __future__ import annotations

from investment_research.orchestration.reports.peer_review_report import render_report
from investment_research.orchestration.state import StockOrchestratorState


def report_node(state: StockOrchestratorState) -> StockOrchestratorState:
    next_state: StockOrchestratorState = dict(state)
    next_state["report_markdown"] = render_report(next_state)
    return next_state

