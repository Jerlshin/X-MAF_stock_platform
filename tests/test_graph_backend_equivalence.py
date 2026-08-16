"""The two graph backends must execute the same nodes in the same order.

`pipeline/graph.py` compiles with LangGraph when it is importable and falls
back to a local sequential runner when it is not. LangGraph is an optional
extra, so both paths are real deployments — and a divergence between them would
change scores depending on which packages happened to be installed, which is
the opposite of the determinism this system promises.

The check is by execution, not by reading: each backend is invoked over a
recording state that appends its own node order, and the two orders must match.
"""

from __future__ import annotations

import pytest

from investment_research.pipeline import graph as graph_module

EXPECTED_ORDER = [
    "fundamental",
    "ingestion",
    "regime",
    "sentiment",
    "combiner",
    "report_view",
]


def _recording_graph(monkeypatch: pytest.MonkeyPatch, *, langgraph_available: bool):
    """Build a graph whose nodes record their name instead of doing work."""

    def make(name: str):
        def node(state):
            next_state = dict(state)
            # `diagnostics` is a declared state field: LangGraph drops any key the
            # TypedDict does not name, so an ad-hoc probe key would vanish.
            next_state["diagnostics"] = [*state.get("diagnostics", []), name]
            return next_state

        return node

    for attribute, name in (
        ("fundamental_node", "fundamental"),
        ("ingestion_node", "ingestion"),
        ("regime_node", "regime"),
        ("sentiment_node", "sentiment"),
        ("combiner_node", "combiner"),
        ("report_node", "report_view"),
    ):
        monkeypatch.setattr(graph_module, attribute, make(name))

    if not langgraph_available:
        real_import = __import__

        def blocked(name, *args, **kwargs):
            if name.startswith("langgraph"):
                raise ImportError("langgraph blocked for this test")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr("builtins.__import__", blocked)

    return graph_module.build_graph()


def _visited(compiled) -> list[str]:
    return list(compiled.invoke({"diagnostics": []})["diagnostics"])


def test_fallback_backend_runs_the_documented_node_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compiled = _recording_graph(monkeypatch, langgraph_available=False)
    assert isinstance(compiled, graph_module._SimpleCompiledGraph)
    assert _visited(compiled) == EXPECTED_ORDER


def test_langgraph_backend_matches_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("langgraph.graph", reason="langgraph is an optional extra")

    compiled = _recording_graph(monkeypatch, langgraph_available=True)
    assert not isinstance(compiled, graph_module._SimpleCompiledGraph)
    assert _visited(compiled) == EXPECTED_ORDER


def test_langgraph_is_not_a_hard_dependency() -> None:
    """It must be declared as an extra, not in the base dependency set."""

    import tomllib
    from pathlib import Path

    pyproject = tomllib.loads(
        (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text("utf-8")
    )
    base = " ".join(pyproject["project"]["dependencies"])
    extras = pyproject["project"]["optional-dependencies"]
    assert "langgraph" not in base
    assert any("langgraph" in item for item in extras.get("langgraph", []))
