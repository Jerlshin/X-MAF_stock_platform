"""Extensible multi-agent investment research graph."""

from __future__ import annotations

from typing import Callable

from investment_research.pipeline.nodes.combiner_node import combiner_node
from investment_research.pipeline.nodes.fundamental_node import fundamental_node
from investment_research.pipeline.nodes.ingestion_node import ingestion_node
from investment_research.pipeline.nodes.regime_node import regime_node
from investment_research.pipeline.nodes.report_node import report_node
from investment_research.pipeline.nodes.sentiment_node import sentiment_node
from investment_research.pipeline.metrics import timed_node
from investment_research.pipeline.state import StockOrchestratorState

# The six node functions are this module's public surface as well as its
# implementation: `build_graph()` resolves them by name at call time, and tests
# substitute them here to record execution order. Naming them in `__all__` is
# what says so — without it they read as unused imports, because `NODE_SEQUENCE`
# refers to them by string.
__all__ = [
    "NODE_SEQUENCE",
    "build_graph",
    "combiner_node",
    "fundamental_node",
    "ingestion_node",
    "regime_node",
    "report_node",
    "sentiment_node",
]


#: The node sequence, declared once. Both backends are derived from this tuple:
#: the fallback runs it in order, and the LangGraph build adds one edge per
#: adjacent pair. It used to be written out three times — a dict, an explicit
#: fallback list, and five `add_edge` calls — so the two backends could drift
#: apart in a way only `tests/test_graph_backend_equivalence.py` would catch.
#:
#: Each entry is (graph node name, metrics stage name, module attribute). The
#: node function is named rather than referenced so `build_graph()` resolves it
#: at call time: tests substitute `graph.fundamental_node` and friends, and a
#: tuple holding the function objects would freeze the originals at import.
NODE_SEQUENCE: tuple[tuple[str, str, str], ...] = (
    ("fundamental", "fundamental", "fundamental_node"),
    ("ingestion", "ingestion", "ingestion_node"),
    ("regime", "regime", "regime_node"),
    ("sentiment", "sentiment", "sentiment_node"),
    ("combiner", "combiner", "combiner_node"),
    ("report", "report_view", "report_node"),
)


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

    nodes = [
        (name, timed_node(stage, globals()[attribute]))
        for name, stage, attribute in NODE_SEQUENCE
    ]

    try:
        from langgraph.graph import END, StateGraph
    except ImportError:
        return _SimpleCompiledGraph([node for _, node in nodes])

    graph = StateGraph(StockOrchestratorState)
    for name, node in nodes:
        graph.add_node(name, node)
    graph.set_entry_point(nodes[0][0])
    for (previous, _), (following, _) in zip(nodes, nodes[1:]):
        graph.add_edge(previous, following)
    graph.add_edge(nodes[-1][0], END)
    return graph.compile()
