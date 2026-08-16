"""Backward-compatible import path for the split HTTP application.

SHIM: introduced by the architecture restructure so this path keeps resolving
while callers migrate. Remove once no reference to `investment_research.api`
remains outside this file.

`main.py` imports `app` from here and `uvicorn investment_research.api:app` is
a documented invocation, so this path must keep serving the identical
application object — not a copy of it.

The module was split, not moved, so lookups consult the app, then the request
schemas, then the worker, then the shared request dependencies. The
leading-underscore names the old module exposed are mapped explicitly: they
were private, but callers bound to them.
"""

from typing import Any

from investment_research import interfaces as _new_root  # noqa: F401

import importlib as _importlib

_targets = tuple(
    _importlib.import_module(name)
    for name in (
        "investment_research.interfaces.http.app",
        "investment_research.interfaces.http.schemas",
        "investment_research.interfaces.http.worker",
        "investment_research.interfaces.http.deps",
    )
)

_RENAMED = {
    "_run_pipeline_isolated": "run_pipeline_isolated",
    "_report_worker": "report_worker",
    "_report_timeout_seconds": "report_timeout_seconds",
    "_serialize_pipeline_result": "serialize_pipeline_result",
    "_enforce_screener_rate_limit": "enforce_screener_rate_limit",
}


def __getattr__(name: str) -> Any:
    resolved = _RENAMED.get(name, name)
    for target in _targets:
        try:
            return getattr(target, resolved)
        except AttributeError:
            continue
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({name for target in _targets for name in dir(target)} | set(_RENAMED))
