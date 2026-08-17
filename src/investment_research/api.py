"""Stable public import path for the HTTP application.

**This is an alias, not a shim.** The distinction matters, and this file used to
claim the opposite of what the architecture record says: `uvicorn
investment_research.api:app` is a documented invocation and is deliberately not
among the breaking changes the restructure permitted, so there is no migration
window at the end of which this module gets deleted. `docs/ARCHITECTURE.md` §4
and `tests/test_pipeline_public_surface.py` both record it as permanent, and
this docstring now agrees with them.

`main.py` imports `app` from here, so this path must keep serving the identical
application object — never a copy of it.

The module was split rather than moved, so lookups consult the app, then the
request schemas, then the worker, then the shared request dependencies. The
leading-underscore names the pre-split module exposed are mapped explicitly:
they were private, but callers bound to them, and
`tests/test_native_runtime.py` still imports `_run_pipeline_isolated` by its old
spelling.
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
