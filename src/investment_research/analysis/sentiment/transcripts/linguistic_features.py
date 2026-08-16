"""
Linguistic features — Axes 1, 2, 3 of the Deception Composite Score.

Axis 1  Hedge Density (HD)           — pure-Python; no spaCy required
Axis 2  Uncertainty/Modal Density (UM) — primary: spaCy POS; fallback: word lookup
Axis 3  Pronoun Deflection (PD)      — primary: spaCy dep parse; fallback: regex

All three functions accept an optional ``nlp`` argument (a loaded spaCy
``Language`` object).  When ``nlp`` is ``None`` — either because spaCy is not
installed or the caller deliberately omitted it — the module falls back to
regexp-based approximations so the pipeline is never blocked.

Formulae (architecture §1.5)
-----------------------------
  HD  = (1000 / W) * Σ_p  w_p · count(p)          [per-1000-word normalisation]
  UM  = (modal_count + weak_verb_count) / finite_verbs
  PD  = (passive_count + distancing_count) / max(1, total_pronoun_count)

All raw outputs are non-negative floats.  Min-max normalisation to [0, 1] is
applied in :mod:`answer_relevance` where all five axes are combined.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Optional

from .deception_lexicon import (
    DISTANCING_TERMS,
    EPISTEMIC_MODALS,
    FIRST_PERSON_PRONOUNS,
    WEAK_COMMITMENT_VERBS,
    count_hedge_weighted,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional spaCy — lazy-loaded once
# ---------------------------------------------------------------------------

try:
    import spacy as _spacy  # type: ignore[import-untyped]

    _SPACY_IMPORTABLE = True
except Exception:
    _spacy = None  # type: ignore[assignment]
    _SPACY_IMPORTABLE = False
    logger.warning(
        "spaCy not installed — UM and PD axes will use regex fallbacks. "
        "`pip install spacy && python -m spacy download en_core_web_sm`"
    )

_nlp_cache: Any = None


def _get_nlp(model: str = "en_core_web_sm") -> Optional[Any]:
    """Lazily load and cache the spaCy model.  Returns ``None`` on any failure."""
    global _nlp_cache
    if _nlp_cache is not None:
        return _nlp_cache
    if not _SPACY_IMPORTABLE:
        return None
    try:
        _nlp_cache = _spacy.load(model)
        logger.info("spaCy model loaded: %s", model)
    except OSError:
        logger.warning(
            "spaCy model '%s' not found — run "
            "`python -m spacy download %s`. Falling back to regex.",
            model,
            model,
        )
        _nlp_cache = None
    except Exception as exc:
        logger.warning("spaCy load failed (%s) — using regex fallbacks.", exc)
        _nlp_cache = None
    return _nlp_cache


# ---------------------------------------------------------------------------
# Regex fallbacks (used when spaCy is absent)
# ---------------------------------------------------------------------------

_FINITE_VERB_APPROX_RE = re.compile(
    r"\b(is|are|was|were|be|been|being|have|has|had|do|does|did"
    r"|will|shall|would|could|should|may|might|must|can|need|dare|ought)\b"
    r"|\b\w+(?:s|ed|ing)\b",  # approximate: any inflected form
    re.IGNORECASE,
)

_FP_RE = re.compile(
    r"\b(" + "|".join(re.escape(p) for p in sorted(FIRST_PERSON_PRONOUNS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)

_DISTANCING_MULTI = sorted(
    [t for t in DISTANCING_TERMS if " " in t], key=len, reverse=True
)
_DISTANCING_SINGLE = [t for t in DISTANCING_TERMS if " " not in t]
_DISTANCING_RE = re.compile(
    "|".join(
        [rf"\b{re.escape(t)}\b" for t in _DISTANCING_MULTI]
        + [rf"\b{re.escape(t)}\b" for t in _DISTANCING_SINGLE]
    ),
    re.IGNORECASE,
)

_MODAL_RE = re.compile(
    r"\b(" + "|".join(re.escape(m) for m in sorted(EPISTEMIC_MODALS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)

_WEAK_VERB_RE = re.compile(
    r"\b(" + "|".join(re.escape(v) for v in sorted(WEAK_COMMITMENT_VERBS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Output container
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LinguisticAxes:
    """Raw (un-normalised) values for the three spaCy-derived axes."""

    hd: float
    """Hedge Density: weighted hedge count per 1 000 words."""

    um: float
    """Uncertainty/Modal Density: (modal + weak-verb) / finite-verbs ∈ [0, 1]."""

    pd: float
    """Pronoun Deflection: (passive + distancing) / total-pronoun ∈ [0, 1]."""


# ---------------------------------------------------------------------------
# Axis 1 — Hedge Density
# ---------------------------------------------------------------------------


def compute_hd(text: str) -> float:
    """Compute Hedge Density per 1 000 words (pure-Python; no spaCy required).

    HD = (1000 / W) × Σ_p  w_p · count(p)

    Parameters
    ----------
    text:
        Any transcript text (turn-level or aggregated).

    Returns
    -------
    float
        HD ≥ 0.  Returns 0.0 for empty input.
    """
    if not text or not text.strip():
        return 0.0

    words = text.split()
    w = len(words)
    if w == 0:
        return 0.0

    weighted_sum = count_hedge_weighted(text)
    return (1000.0 / w) * weighted_sum


# ---------------------------------------------------------------------------
# Axis 2 — Uncertainty / Modal Density
# ---------------------------------------------------------------------------


def compute_um(text: str, nlp: Optional[Any] = None) -> float:
    """Compute Uncertainty/Modal Density.

    UM = (epistemic_modal_count + weak_commitment_verb_count) / finite_verb_count

    Primary path (spaCy available):
        Modal tokens identified by POS tag ``MD``.
        Weak-commitment verbs matched by lemma lookup via ``token.lemma_``.
        Finite verbs counted as tokens with POS ``VERB`` or ``AUX`` that are
        not infinitive markers.

    Fallback (no spaCy):
        Count modals and weak verbs by word-boundary regex.
        Estimate finite verb count as ``max(1, total_words / 8)`` — a rough
        heuristic that keeps the denominator plausible for typical sentence
        lengths.

    Returns
    -------
    float
        UM ∈ [0, ∞).  Values are min-max clipped in :mod:`answer_relevance`.
    """
    if not text or not text.strip():
        return 0.0

    if nlp is None:
        nlp = _get_nlp()

    # ── spaCy primary path ────────────────────────────────────────────────────
    if nlp is not None:
        try:
            doc = nlp(text[:50_000])  # guard against very long texts
            modal_count = sum(
                1
                for t in doc
                if t.tag_ == "MD" and t.lower_ in EPISTEMIC_MODALS
            )
            weak_count = sum(
                1
                for t in doc
                if t.pos_ in ("VERB", "AUX") and t.lemma_ in WEAK_COMMITMENT_VERBS
            )
            finite_verbs = sum(
                1
                for t in doc
                if t.pos_ in ("VERB", "AUX") and t.tag_ not in ("VB", "VBG")
            )
            if finite_verbs == 0:
                return 0.0
            return (modal_count + weak_count) / finite_verbs
        except Exception as exc:
            logger.warning("compute_um spaCy path failed (%s) — using fallback.", exc)

    # ── Regex fallback ────────────────────────────────────────────────────────
    modal_count = len(_MODAL_RE.findall(text))
    weak_count = len(_WEAK_VERB_RE.findall(text))
    word_count = max(1, len(text.split()))
    finite_verb_estimate = max(1, word_count // 8)
    return (modal_count + weak_count) / finite_verb_estimate


# ---------------------------------------------------------------------------
# Axis 3 — Pronoun Deflection
# ---------------------------------------------------------------------------


def compute_pd(text: str, nlp: Optional[Any] = None) -> float:
    """Compute Pronoun Deflection ratio.

    PD = (passive_voice_count + distancing_count) / max(1, total_pronoun_count)

    where ``total_pronoun_count`` = first_person + distancing + passive.

    Primary path (spaCy available):
        Passive voice counted via ``token.dep_ == "nsubjpass"``.
        First-person pronouns: ``token.pos_ == "PRON"`` and
            ``token.lower_`` in ``FIRST_PERSON_PRONOUNS``.
        Distancing terms: multi-word phrases and single words from
            ``DISTANCING_TERMS`` matched by regex (spaCy doesn't have
            multi-word dep-label for these).

    Fallback (no spaCy):
        Passive voice is undetectable — its count is 0.
        First-person and distancing counted by regex.

    Returns
    -------
    float
        PD ∈ [0, 1].
    """
    if not text or not text.strip():
        return 0.0

    if nlp is None:
        nlp = _get_nlp()

    distancing_count = len(_DISTANCING_RE.findall(text))
    fp_count_regex = len(_FP_RE.findall(text))

    # ── spaCy primary path (adds passive count) ───────────────────────────────
    if nlp is not None:
        try:
            doc = nlp(text[:50_000])
            passive_count = sum(1 for t in doc if t.dep_ == "nsubjpass")
            fp_count = sum(
                1
                for t in doc
                if t.pos_ == "PRON" and t.lower_ in FIRST_PERSON_PRONOUNS
            )
            total = max(1, fp_count + distancing_count + passive_count)
            return min(1.0, (passive_count + distancing_count) / total)
        except Exception as exc:
            logger.warning("compute_pd spaCy path failed (%s) — using fallback.", exc)

    # ── Regex fallback (no passive detection) ────────────────────────────────
    total = max(1, fp_count_regex + distancing_count)
    return min(1.0, distancing_count / total)


# ---------------------------------------------------------------------------
# Convenience aggregator
# ---------------------------------------------------------------------------


def compute_linguistic_axes(text: str, nlp: Optional[Any] = None) -> LinguisticAxes:
    """Compute all three spaCy-derived axes from a single text block.

    Parameters
    ----------
    text:
        Typically the concatenated executive-answer text from Q&A turns.
    nlp:
        Pre-loaded spaCy ``Language`` object.  If ``None``, the module
        attempts to load it lazily; falls back to regex on failure.

    Returns
    -------
    LinguisticAxes
        Raw (un-normalised) HD, UM, PD values.
    """
    if nlp is None:
        nlp = _get_nlp()

    return LinguisticAxes(
        hd=compute_hd(text),
        um=compute_um(text, nlp=nlp),
        pd=compute_pd(text, nlp=nlp),
    )
