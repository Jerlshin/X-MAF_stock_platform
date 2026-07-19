"""Narrative sub-package — anchor building and grounded LLM synthesis."""

from .anchor_builder import (
    build_anchor,
    build_anchors_from_indices,
    build_deception_anchor,
    build_modality_narrative_drivers,
)
from .synthesizer import (
    build_template_narrative,
    synthesize_narrative,
    validate_narrative,
)

__all__ = [
    "build_anchor",
    "build_anchors_from_indices",
    "build_deception_anchor",
    "build_modality_narrative_drivers",
    "build_template_narrative",
    "synthesize_narrative",
    "validate_narrative",
]
