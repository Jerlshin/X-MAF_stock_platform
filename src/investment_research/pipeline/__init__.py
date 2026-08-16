"""Execution topology and the composition root (boundary B7).

This is the one layer permitted to know about every layer below it: it owns the
state contract, the graph, the node wrappers, run assembly, the manifest
lifecycle, and run metrics. Concentrating that permission here is what lets
every *other* boundary forbid it.

Nothing is imported eagerly — importing this package must stay cheap so that a
CLI, a scheduled job, or a test can reach one module without loading the whole
pipeline.
"""
