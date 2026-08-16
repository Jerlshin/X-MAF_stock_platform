"""Bounded analytical engines.

Each transforms `contracts` inputs into `contracts` outputs: fundamental
factors and ranks, regime classification, the sentiment cascade, ownership
signals, capital returns, valuation, and long-term narrative.

May import `platform` and `contracts` only. This is where the project's stated
rule — "agents import repositories, never providers" — becomes structurally
true rather than aspirational: no module here can reach a database or a network
client, because `data/` is not on its allow-list.
"""
