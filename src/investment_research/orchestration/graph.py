"""Extensible multi-agent investment research graph."""

from __future__ import annotations

from typing import Callable

from investment_research.orchestration.nodes.combiner_node import combiner_node
from investment_research.orchestration.nodes.fundamental_node import fundamental_node
from investment_research.orchestration.nodes.ingestion_node import ingestion_node
from investment_research.orchestration.nodes.regime_node import regime_node
from investment_research.orchestration.nodes.report_node import report_node
from investment_research.orchestration.nodes.sentiment_node import sentiment_node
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

    try:
        from langgraph.graph import END, StateGraph
    except ImportError:
        return _SimpleCompiledGraph(
            [fundamental_node, ingestion_node, regime_node, sentiment_node, combiner_node, report_node]
        )

    graph = StateGraph(StockOrchestratorState)
    graph.add_node("fundamental", fundamental_node)
    graph.add_node("ingestion", ingestion_node)
    graph.add_node("sentiment", sentiment_node)
    graph.add_node("regime", regime_node)
    graph.add_node("combiner", combiner_node)
    graph.add_node("report", report_node)
    graph.set_entry_point("fundamental")
    graph.add_edge("fundamental", "ingestion")
    graph.add_edge("ingestion", "regime")
    graph.add_edge("regime", "sentiment")
    graph.add_edge("sentiment", "combiner")
    graph.add_edge("combiner", "report")
    graph.add_edge("report", END)
    return graph.compile()
