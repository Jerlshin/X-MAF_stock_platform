"""
LangGraph graph definition — Step 14.

Compiles the X-MAF sentiment pipeline as a :class:`StateGraph` with a single
active node (``sentiment_analysis``).  The downstream technical-analysis,
backtesting, and output nodes are registered as stubs; they will be wired in
Phase 4 once the respective engines are implemented.

Usage
-----
::

    from investment_research.xmaf.state_machine.graph import build_graph

    app = build_graph()
    result = app.invoke({
        "ticker": "NVDA",
        "lookback_days": 7,
        "text_corpus_stream": [...],
        "market_regime": {"label": "STABLE_BULL", "volatility": 0.18, ...},
    })
    factor = result["sentiment_analysis_report"]

Offline note
------------
``langgraph`` is a soft dependency.  When it is absent (e.g. in CI without the
full requirements.txt), :func:`build_graph` raises an :exc:`ImportError` with a
clear install hint rather than crashing at module import time.  All other
X-MAF modules remain importable and testable without LangGraph installed.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

logger = logging.getLogger(__name__)

try:
    from langgraph.graph import END, StateGraph

    _LANGGRAPH_AVAILABLE = True
except ImportError:
    _LANGGRAPH_AVAILABLE = False
    logger.warning(
        "langgraph is not installed — graph.build_graph() will raise. "
        "Install with: pip install langgraph"
    )

from investment_research.xmaf.state_machine.nodes.sentiment_node.engine import SentimentNode
from investment_research.xmaf.state_machine.state import GraphState


def _stub_node(name: str):
    """Return a no-op passthrough node that logs a warning when invoked."""

    def _node(state: Dict[str, Any]) -> Dict[str, Any]:
        logger.warning("Stub node '%s' invoked — not yet implemented.", name)
        return {}

    _node.__name__ = name
    return _node


def build_graph():
    """Compile and return the LangGraph application.

    Returns
    -------
    CompiledStateGraph
        A runnable LangGraph application.

    Raises
    ------
    ImportError
        If ``langgraph`` is not installed.
    """
    if not _LANGGRAPH_AVAILABLE:
        raise ImportError(
            "langgraph is required to build the X-MAF graph. "
            "Install it with: pip install langgraph"
        )

    graph: StateGraph = StateGraph(GraphState)

    # ── Active nodes ──────────────────────────────────────────────────────────
    graph.add_node("sentiment_analysis", SentimentNode())

    # ── Stub nodes (Phase 4) ──────────────────────────────────────────────────
    graph.add_node("technical_analysis", _stub_node("technical_analysis"))
    graph.add_node("backtesting",        _stub_node("backtesting"))
    graph.add_node("output_layer",       _stub_node("output_layer"))

    # ── Edges ─────────────────────────────────────────────────────────────────
    graph.set_entry_point("sentiment_analysis")
    graph.add_edge("sentiment_analysis", "technical_analysis")
    graph.add_edge("technical_analysis", "backtesting")
    graph.add_edge("backtesting",        "output_layer")
    graph.add_edge("output_layer",       END)

    return graph.compile()
