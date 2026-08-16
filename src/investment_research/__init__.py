"""Unified, extensible investment research system.

This module deliberately imports almost nothing. Python executes a parent
package's ``__init__`` before any submodule, so an eager import here is applied
to *every* import of *any* module in the tree: importing the 60-line ``paths``
module used to pull in 159 internal modules along with pandas, NumPy, XGBoost,
SQLAlchemy, and the sentiment stack. Keeping this file lazy is what allows the
package to be imported a layer at a time, and is what makes the architectural
boundaries in ``docs/ARCHITECTURE.md`` checkable at all.

``configure_native_runtime()`` is the one deliberate exception: it must run
before any scientific library initialises its native thread pool, otherwise the
OpenMP runtime can abort the process while a second LambdaMART model loads.
"""

from typing import TYPE_CHECKING, Any

from investment_research.platform.native_runtime import configure_native_runtime

# Must run before any import pulls in pandas, NumPy, or XGBoost.
configure_native_runtime()

__version__ = "0.1.0"

__all__ = ["build_graph", "configure_native_runtime", "run_live_pipeline"]

# Deprecated re-exports, resolved lazily via PEP 562. The fully-qualified import
# paths below are the supported spelling and are what the README documents.
# Retained for one release so `from investment_research import run_live_pipeline`
# keeps working; remove once the deprecation window closes.
_LAZY_EXPORTS = {
    "build_graph": ("investment_research.orchestration.graph", "build_graph"),
    "run_live_pipeline": (
        "investment_research.orchestration.live_runner",
        "run_live_pipeline",
    ),
}

if TYPE_CHECKING:  # pragma: no cover - import-time typing only
    from investment_research.orchestration.graph import build_graph
    from investment_research.orchestration.live_runner import run_live_pipeline


def __getattr__(name: str) -> Any:
    """Resolve the deprecated top-level re-exports on first access."""

    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    from importlib import import_module

    value = getattr(import_module(target[0]), target[1])
    globals()[name] = value  # Cache so later lookups skip this path entirely.
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
