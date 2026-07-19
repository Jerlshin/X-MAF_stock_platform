"""Transcripts sub-package — corporate earnings call deception analysis pipeline."""

from .segmenter import QAPair, SegmentedTranscript, SpeakerTurn, segment_transcript
from .deception_lexicon import (
    DEFLECTION_TEMPLATES,
    DISTANCING_TERMS,
    EPISTEMIC_MODALS,
    FIRST_PERSON_PRONOUNS,
    HEDGE_LEXICON,
    NUMERIC_CONTENT_RE,
    WEAK_COMMITMENT_VERBS,
    count_hedge_weighted,
)
from .linguistic_features import LinguisticAxes, compute_hd, compute_linguistic_axes, compute_pd, compute_um
from .answer_relevance import DeceptionScore, compute_deception_composite

__all__ = [
    # segmenter
    "SpeakerTurn",
    "QAPair",
    "SegmentedTranscript",
    "segment_transcript",
    # lexicon
    "HEDGE_LEXICON",
    "DEFLECTION_TEMPLATES",
    "DISTANCING_TERMS",
    "FIRST_PERSON_PRONOUNS",
    "EPISTEMIC_MODALS",
    "WEAK_COMMITMENT_VERBS",
    "NUMERIC_CONTENT_RE",
    "count_hedge_weighted",
    # linguistic features
    "LinguisticAxes",
    "compute_hd",
    "compute_um",
    "compute_pd",
    "compute_linguistic_axes",
    # composite
    "DeceptionScore",
    "compute_deception_composite",
]
