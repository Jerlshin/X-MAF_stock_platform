"""Unified, extensible investment research system."""

from investment_research.native_runtime import configure_native_runtime

# This must run before graph/live-runner imports load pandas, NumPy, or XGBoost.
configure_native_runtime()

from investment_research.orchestration.graph import build_graph
from investment_research.orchestration.live_runner import run_live_pipeline

__all__ = ["build_graph", "configure_native_runtime", "run_live_pipeline"]
