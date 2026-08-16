"""Projection of canonical store rows into market-neutral contract types.

This is the seam that keeps the analysis layer market-neutral: India-specific
normalisation happens here, and the agents receive the same
`FundamentalSnapshot`, price frame, and evidence shapes regardless of market.

Named `projection` rather than `adapters` to distinguish it from provider
adapters, which sit in acquisition and face outward.
"""
