"""Backward-compatible import path for the manifest and replay modules.

SHIM: introduced by the architecture restructure so this path keeps resolving
while callers migrate. Remove once no reference to
`investment_research.orchestration.run_manifest` remains outside this file.

Unlike the other shims this module was *split*, not moved, so lookups consult
`pipeline.manifest` first and `pipeline.replay` second. Attribute access is
forwarded rather than re-exported by name, so the shim cannot drift from the
modules it fronts.
"""

from typing import Any

from investment_research import pipeline as _new_root  # noqa: F401

import importlib as _importlib

_targets = (
    _importlib.import_module("investment_research.pipeline.manifest"),
    _importlib.import_module("investment_research.pipeline.replay"),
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
