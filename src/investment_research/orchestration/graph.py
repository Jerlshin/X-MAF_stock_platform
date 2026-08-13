"""Extensible multi-agent investment research graph."""

from __future__ import annotations

from typing import Callable

from investment_research.orchestration.nodes.combiner_node import combiner_node
from investment_research.orchestration.nodes.fundamental_node import fundamental_node
from investment_research.orchestration.nodes.ingestion_node import ingestion_node
from investment_research.orchestration.nodes.regime_node import regime_node
from investment_research.orchestration.nodes.report_node import report_node
from investment_research.orchestration.nodes.sentiment_node import sentiment_node
from investment_research.orchestration.metrics import timed_node
from investment_research.orchestration.state import StockOrchestratorState


class _SimpleCompiledGraph:
    """Small local fallback used when langgraph is not installed yet."""

    def __init__(self, nodes: list[Callable[[StockOrchestratorState], StockOrchestratorState]]) -> None:
        self._nodes = nodes

    def invoke(self, state: StockOrchestratorState) -> StockOrchestratorState:
        current = state
        for node in self._nodes:
            current = node(current)
        return current


def build_graph():
    """Build the graph with ingestion and regime context upstream of sentiment."""

    nodes = {
        "fundamental": timed_node("fundamental", fundamental_node),
        "ingestion": timed_node("ingestion", ingestion_node),
        "regime": timed_node("regime", regime_node),
        "sentiment": timed_node("sentiment", sentiment_node),
        "combiner": timed_node("combiner", combiner_node),
        "report": timed_node("report_view", report_node),
    }

    try:
        from langgraph.graph import END, StateGraph
    except ImportError:
        return _SimpleCompiledGraph(
            [
                nodes["fundamental"],
                nodes["ingestion"],
                nodes["regime"],
                nodes["sentiment"],
                nodes["combiner"],
                nodes["report"],
            ]
        )

    graph = StateGraph(StockOrchestratorState)
    for name, node in nodes.items():
        graph.add_node(name, node)
    graph.set_entry_point("fundamental")
    graph.add_edge("fundamental", "ingestion")
    graph.add_edge("ingestion", "regime")
    graph.add_edge("regime", "sentiment")
    graph.add_edge("sentiment", "combiner")
    graph.add_edge("combiner", "report")
    graph.add_edge("report", END)
    return graph.compile()
