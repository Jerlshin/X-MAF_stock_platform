"""News evidence archive, query planning, and domain policy.

Recorded verdict: keep separate from the canonical store. It is an
append-heavy archive with a cost ledger whose access pattern differs; revisit
at the PostgreSQL cutover.
"""
