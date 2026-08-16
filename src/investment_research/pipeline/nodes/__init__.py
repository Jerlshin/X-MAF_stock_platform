"""Graph node wrappers.

Each node is a thin adapter: it reads its inputs from the state, delegates to an
engine in `analysis/` or `scoring/`, isolates failure per ticker, and returns a
new state. Analytical logic never lives here.
"""
