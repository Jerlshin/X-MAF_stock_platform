"""Demo runner for the phase 1 orchestrator skeleton."""

from __future__ import annotations

from investment_research.orchestration.graph import build_graph
from investment_research.data.fundamental.store import SnapshotStore


def main() -> None:
    store = SnapshotStore("data/fundamental_snapshots.sqlite")
    snapshots = store.load_latest_snapshots()
    graph = build_graph()
    final_state = graph.invoke(
        {
            "run_id": "demo",
            "as_of_date": "",
            "horizon": "long_term",
            "tickers": [snapshot.ticker for snapshot in snapshots],
            "fundamental_snapshots": snapshots,
            "diagnostics": [],
            "errors": {},
        }
    )
    print(final_state.get("report_markdown", ""))


if __name__ == "__main__":
    main()

