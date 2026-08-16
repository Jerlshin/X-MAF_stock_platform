"""Ownership record storage.

Deliberately does not re-export the record types or the signal computation.
This `__init__` used to import `analysis.ownership.signals`, which imported
`data.ownership.store`, which re-entered this module — a cycle that only stayed
hidden because nothing imported the two halves in the wrong order.

Import what you need directly:

    from investment_research.contracts.ownership import OwnershipSnapshot
    from investment_research.data.ownership.store import OwnershipStore
    from investment_research.analysis.ownership.signals import build_ownership_overlay
"""
