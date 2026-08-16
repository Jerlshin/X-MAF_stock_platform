"""Backward-compatible import path for `investment_research.scoring.label_policy`.

SHIM: introduced by the architecture restructure so this path keeps resolving
while callers migrate. Remove once no reference to `investment_research.orchestration.combiner.label_policy`
remains outside this file.

Attribute access is forwarded rather than re-exported by name, so the shim
cannot drift from the module it fronts — including for names that a star
import would skip.
"""

from typing import Any

from investment_research import scoring as _new_root  # noqa: F401

import importlib as _importlib

_target = _importlib.import_module("investment_research.scoring.label_policy")


def __getattr__(name: str) -> Any:
    return getattr(_target, name)


def __dir__() -> list[str]:
    return dir(_target)
