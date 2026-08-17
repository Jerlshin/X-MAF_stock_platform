"""Reading a value that may arrive as a typed object or as a plain mapping.

This is not a convenience module. It encodes one architectural fact: a live run
carries typed dataclasses through the graph, and a replay reconstructs the same
state from JSON, so anything that reads scored state has to accept both shapes.
Every layer that reads state had rediscovered that fact and written its own
copy — four `_field`, three `_object_field`, and four `_number`, byte-identical
across `pipeline/`, `reporting/`, `scoring/`, and `analysis/`. Eleven copies of
a rule mean a fix reaches one caller and silently misses ten.

`platform/` is the right home because the rule is about *representation*, not
about any subject: it uses nothing but the standard library, and every layer
above is allowed to import it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any


def field_of(payload: Any, name: str, default: Any = None) -> Any:
    """Read `name` from a mapping or an object, returning `default` if absent.

    `None` in yields `default` out, so a missing branch of state does not need
    a guard at every call site.

    The check is `Mapping`, not `dict`. Both spellings existed in the tree; this
    is the more general one and it changes no existing behaviour, because a dict
    is a Mapping. A non-dict mapping used to fall through to `getattr` and
    silently return the default, which is the one case where the two differed
    and the `dict` spelling was simply wrong.
    """

    if payload is None:
        return default
    if isinstance(payload, Mapping):
        return payload.get(name, default)
    return getattr(payload, name, default)


def finite_float(value: Any) -> float | None:
    """Coerce to float, or `None` for anything unusable.

    NaN and ±inf become `None` rather than propagating: a non-finite number
    that reaches a report renders as a real value, which is the fail-closed
    rule's exact failure mode — unavailable evidence must stay unavailable, not
    become a printable placeholder.
    """

    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


__all__ = ["field_of", "finite_float"]
