"""Diagnostic string conventions shared by the assembly modules.

Every stage reports what it did — or why it could not — into a flat list of
`kind:subject=status` strings that end up in the manifest and the report. A
failure becomes a diagnostic, never an exception that aborts the run, which is
the assembly-level half of the per-ticker isolation rule.
"""

from __future__ import annotations


def compact_error(exc: Exception, limit: int = 140) -> str:
    """Render an exception as one bounded, whitespace-collapsed line.

    Provider errors arrive as multi-line tracebacks and HTML bodies. They are
    kept because the reason a source failed is evidence, and truncated because
    a diagnostic list is read by a human.
    """

    text = " ".join(str(exc).split())
    return text[: limit - 3].rstrip() + "..." if len(text) > limit else text
