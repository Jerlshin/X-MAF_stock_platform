"""Turn runtime objects into plain JSON-able values.

The tree grew four near-identical `_model_dump` helpers — one in the CLI, one
in the HTTP layer, and two more beside them — because the state carries a mix
of pydantic models, dataclasses, and plain objects, and every serializer had to
cope with all three. One definition means a payload key cannot differ between
the CLI's `--json` output and the HTTP response for the same object.

Serialization deliberately never fails: an object that cannot be represented
becomes its string form rather than raising. A report that omits one field is
recoverable; a report that could not be written is not.
"""

from __future__ import annotations

from typing import Any


def model_dump(value: Any) -> dict[str, Any]:
    """Return a dict view of a pydantic model, dataclass, or plain object."""

    if hasattr(value, "model_dump"):
        try:
            return value.model_dump(mode="json")
        except TypeError:
            return value.model_dump()
    if hasattr(value, "dict"):
        return value.dict()
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "__dict__"):
        return dict(value.__dict__)
    return {"value": str(value)}


__all__ = ["model_dump"]
