"""Versioned deterministic composition of component signals into a score.

This layer owns the published score, label, and confidence: dimension weights,
metric membership and direction, eligibility thresholds, horizon policy, the
label vocabulary, and label-stability hysteresis.

It may import `platform` and `contracts`, and nothing else. That restriction is
the point of the boundary. The engines under `analysis/` — including the
display-only capital-returns, valuation, and long-term analytics — are
structurally unreachable from here, so "display-only output cannot change the
score" stops being a convention enforced by review and becomes a property of
the import graph.

These contracts are governed by `combiner-v3`, `fundamental-rank-v3`,
`confidence-v2`, and `label-stability-v1`. They change on a release cadence
measured in months and require promotion evidence — unlike the pipeline that
calls them, which changes daily. That difference in change cadence and
approval is why they do not share a package.
"""
