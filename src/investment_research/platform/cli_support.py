"""Shared output conventions for the command-line tools.

Ten console scripts each had their own `print(json.dumps(...))`, and the
argument tuples had drifted: some sorted keys, some did not, some coerced
unknown values with `str` and some raised on them. That drift is invisible
until two tools disagree about the same payload.

The parameters stay explicit at each call site rather than being unified,
because CLI stdout is a frozen contract — a tool that did not sort its keys
must keep not sorting them. What is shared is the definition, so the next tool
does not invent an eleventh variant.
"""

from __future__ import annotations

import json
from typing import Any, Callable


def emit_json(
    payload: Any,
    *,
    indent: int = 2,
    sort_keys: bool = True,
    default: Callable[[Any], Any] | None = str,
) -> None:
    """Print a payload as JSON on stdout."""

    print(json.dumps(payload, indent=indent, sort_keys=sort_keys, default=default))


__all__ = ["emit_json"]
