"""Every version constant that governs a published or serialized artifact.

These constants are the mechanism by which a consumer knows whether a stored
manifest, a replayed score, or a rendered view is still compatible with the
code reading it. They were spread across five modules, which made the
version-bump rule impossible to check: nothing could enumerate "the versions".

**A structural move is not a semantic change.** Relocating code must never bump
one of these — doing so would falsely signal a policy change and invalidate the
promotion and replay evidence recorded against the old value.

Bumping one *is* required when the thing it names changes meaning: a scoring or
confidence policy change, a label-policy change, or a change to the shape of a
serialized contract. That must land together with regenerated promotion/replay
evidence.

Parser-lineage versions (`nse-bhavcopy-v1`, `indianapi-v1`, …) deliberately stay
next to their parsers: they record which code produced a stored row, are not
part of any cross-layer contract, and change independently.
"""

from __future__ import annotations

from typing import Final

# --- Run manifest and scoring bundle -----------------------------------------
# Schema versions describe the serialized shape. v1 remains readable so old
# manifests can still be loaded; v2 is what new runs write.
MANIFEST_SCHEMA_VERSION: Final = "1.0"
SCORING_INPUT_SCHEMA_VERSION: Final = "1.0"
MANIFEST_SCHEMA_VERSION_V2: Final = "2.0"
SCORING_INPUT_SCHEMA_VERSION_V2: Final = "2.0"

# --- Scoring policy ----------------------------------------------------------
# Changing any of these changes a published score, label, or confidence value,
# and requires promotion evidence.
SCORE_POLICY_VERSION: Final = "combiner-v3"
FUNDAMENTAL_SCORE_POLICY_VERSION: Final = "fundamental-rank-v3"
CONFIDENCE_POLICY_VERSION: Final = "confidence-v2"
LABEL_POLICY_VERSION: Final = "label-stability-v1"

# --- Display-only analytical policies ----------------------------------------
# These govern Phase 6-8 output. That output is display-only: it must never
# alter the combined score, the published label, or the canonical scoring
# digest. The version still matters because the values are rendered and stored.
CAPITAL_RETURNS_POLICY_VERSION: Final = "capital-returns-v1"
WACC_POLICY_VERSION: Final = "india-sector-wacc-range-v1-2026"
VALUATION_POLICY_VERSION: Final = "valuation-v1"
LONG_TERM_ANALYSIS_POLICY_VERSION: Final = "long-term-analysis-v1"

# --- Serialized view models --------------------------------------------------
# One version per progressively richer view. The retail, analyst, API, and PDF
# surfaces all render from these, so a shape change is externally visible.
REPORT_VIEW_VERSION: Final = "retail-view-v3"
CAPITAL_RETURNS_REPORT_VIEW_VERSION: Final = "retail-view-v4"
VALUATION_REPORT_VIEW_VERSION: Final = "retail-view-v5"
LONG_TERM_REPORT_VIEW_VERSION: Final = "retail-view-v6"

# --- Observability -----------------------------------------------------------
# Run metrics are deliberately excluded from the canonical scoring payload, so
# this version tracks only the diagnostic shape.
RUN_METRICS_VERSION: Final = "run-metrics-v1"


__all__ = [
    "CAPITAL_RETURNS_POLICY_VERSION",
    "CAPITAL_RETURNS_REPORT_VIEW_VERSION",
    "CONFIDENCE_POLICY_VERSION",
    "FUNDAMENTAL_SCORE_POLICY_VERSION",
    "LABEL_POLICY_VERSION",
    "LONG_TERM_ANALYSIS_POLICY_VERSION",
    "LONG_TERM_REPORT_VIEW_VERSION",
    "MANIFEST_SCHEMA_VERSION",
    "MANIFEST_SCHEMA_VERSION_V2",
    "REPORT_VIEW_VERSION",
    "RUN_METRICS_VERSION",
    "SCORE_POLICY_VERSION",
    "SCORING_INPUT_SCHEMA_VERSION",
    "SCORING_INPUT_SCHEMA_VERSION_V2",
    "VALUATION_POLICY_VERSION",
    "VALUATION_REPORT_VIEW_VERSION",
    "WACC_POLICY_VERSION",
]
