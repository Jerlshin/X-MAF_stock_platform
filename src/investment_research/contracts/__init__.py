"""Domain types and policy versions that cross architectural boundaries.

Every type in this package is a contract between layers, and every schema or
policy version constant that governs a serialized artifact lives here. Nothing
in this package performs I/O — no database, no network, no filesystem — because
these types are deserialized during replay, where any side effect would break
determinism.

Concentrating them makes replay compatibility a property of one package, and
makes the version-bump rule mechanically checkable: a semantic change to a
serialized contract must bump its constant in `versions.py`.
"""
