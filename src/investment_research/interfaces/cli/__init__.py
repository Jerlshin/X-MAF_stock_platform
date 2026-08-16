"""Command-line entry points.

One module per console script, so "which commands exist" is answered by
listing a directory instead of grepping for `def main`. Three of these were
`main()` functions living at the bottom of large ingestion and audit modules,
which meant importing the ingestion pipeline also defined a CLI.

Flags, choices, defaults, stdout layout, and exit codes are a frozen contract
(plan §14.1) — these modules moved the entry point, never the interface.
"""
