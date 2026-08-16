"""Static reference data: universes, taxonomies, and identifier mappings.

Facts about the world that are neither fetched nor computed — which index a
symbol belongs to, what a company is called, which tickers make up a default
universe. They change on a human cadence, not a market one.

This package exists because these constants previously lived inside
`orchestration/live_runner.py`, the pipeline composition root. Three lower
layers needed them and could only reach them by importing *upward* into the
pipeline, via deferred imports that hid the resulting cycles from every static
tool. Giving reference data its own boundary near the bottom of the stack
removes that inversion, and gives a second market an obvious place to declare
its universe.

May depend on: platform, contracts. Nothing else.
"""
