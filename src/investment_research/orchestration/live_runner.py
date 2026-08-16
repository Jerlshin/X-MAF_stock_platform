"""Backward-compatible import path for the split pipeline composition root.

SHIM: introduced by the architecture restructure so this path keeps resolving
while callers migrate. Remove once no reference to
`investment_research.orchestration.live_runner` remains outside this file.

This module was split seven ways, not moved, so lookups consult each successor
in turn. The order matters only for names that appear in more than one — none
currently do. Attribute access is forwarded rather than re-exported by name, so
the shim cannot drift from the modules it fronts.

    run_live_pipeline, LivePipelineResult  -> pipeline.runner
    RunRequest, ResolvedRun               -> pipeline.assembly.config
    input loaders                          -> pipeline.assembly.inputs
    model-feature resolution + safety gate -> pipeline.assembly.model_features
    ownership overlay                      -> pipeline.assembly.ownership
    artifact writing                       -> pipeline.assembly.artifacts
    ticker catalog                         -> data.reference.ticker_catalog
    ownership refresh                      -> data.ingestion.ownership_refresh
"""

from typing import Any

from investment_research import pipeline as _new_root  # noqa: F401

import importlib as _importlib

_targets = tuple(
    _importlib.import_module(name)
    for name in (
        "investment_research.pipeline.runner",
        "investment_research.pipeline.assembly.config",
        "investment_research.pipeline.assembly.inputs",
        "investment_research.pipeline.assembly.model_features",
        "investment_research.pipeline.assembly.ownership",
        "investment_research.pipeline.assembly.artifacts",
        "investment_research.data.reference.ticker_catalog",
        "investment_research.data.reference.company_names",
        "investment_research.data.reference.universes",
        "investment_research.data.ingestion.ownership_refresh",
        "investment_research.contracts.market",
        "investment_research.platform.settings.runtime",
    )
)


def __getattr__(name: str) -> Any:
    for target in _targets:
        try:
            return getattr(target, name)
        except AttributeError:
            continue
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({name for target in _targets for name in dir(target)})
