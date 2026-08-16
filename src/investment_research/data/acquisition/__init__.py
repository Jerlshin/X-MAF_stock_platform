"""All network I/O.

The only layer permitted to open a socket. Everything that talks to a provider,
an exchange archive, a news API, or a filings endpoint lives here, behind one
status vocabulary (`contracts/coverage.py`).

The central rule is that **a missing item is a status, not an exception**: a
provider that cannot supply one symbol still returns the rest of the universe.
Only conditions that make the whole call meaningless — an unusable key, an
exhausted budget — raise.
"""
