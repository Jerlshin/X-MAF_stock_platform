"""Cascade sub-package — tiered signal filtering pipeline."""

from .tier0_gate import apply_tier0_gate
from .tier1_finbert import AnnotatedSignal, apply_tier1_finbert
from .tier2_llm import (
    EvasionVerdict,
    Tier2Driver,
    Tier2Result,
    run_qa_evasion_check,
    run_tier2_scoring,
)

__all__ = [
    "apply_tier0_gate",
    "apply_tier1_finbert",
    "AnnotatedSignal",
    "Tier2Driver",
    "Tier2Result",
    "EvasionVerdict",
    "run_tier2_scoring",
    "run_qa_evasion_check",
]
