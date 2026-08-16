"""Delivery surfaces (boundary B8): CLI commands and the HTTP application.

This is the only layer that knows what "public API" means. It may reach
`pipeline/` for a run and `data/` for read-only queries; it may not reach into
`analysis/`, `scoring/`, or `reporting/` internals, because a delivery surface
that composes analysis is a second pipeline.

Nothing is imported eagerly: a CLI must not pay for the HTTP stack, and the
HTTP app must not pay for every CLI.
"""
