"""
Answer Relevance — Axes 4 and 5 of the Deception Composite Score, plus the
full DS composite and the transcript directional score.

Axis 4  Answer Relevance Decay (ARD)  — MiniLM cosine; fallback: 0.0
Axis 5  Non-Answer Ratio (NAR)         — pure-Python; no ML required

Composite formula (architecture §1.5)
--------------------------------------
  DS = 0.30·ARD̂ + 0.25·HD̂ + 0.20·UM̂ + 0.15·PD̂ + 0.10·NAR̂   ∈ [0, 1]

where  ̂  denotes min-max normalisation against fixed baseline bounds.  The
bounds will be recalibrated against historical transcripts in step 15; the
structure is designed so that only the constants in ``config.py`` change.

Transcript directional score (architecture §1.5)
-------------------------------------------------
  s_transcript = −(2·DS − 1) · 𝟙[DS > DS_LOW_THRESHOLD]
                ∈ [−1, 0]

Evasion pulls the transcript signal bearish.  DS below the LOW threshold
(0.33) contributes zero score — the transcript is considered clean.

Graceful degradation
--------------------
  - sentence-transformers absent → ARD = 0.0 (conservative; no false positives)
  - spaCy absent                 → HD still computed; UM/PD use regex fallbacks
  - All failures log WARNING; DS is always emitted; pipeline never stalls.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from investment_research.xmaf.state_machine.nodes.sentiment_node.config import (
    DS_AXIS_WEIGHTS,
    DS_HIGH_THRESHOLD,
    DS_LOW_THRESHOLD,
)

from .deception_lexicon import has_numeric_content, is_deflection
from .linguistic_features import LinguisticAxes, compute_linguistic_axes
from .segmenter import QAPair, SegmentedTranscript

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional sentence-transformers — lazy-loaded once
# ---------------------------------------------------------------------------

try:
    from sentence_transformers import SentenceTransformer  # type: ignore[import-untyped]

    _SBERT_IMPORTABLE = True
except Exception:
    SentenceTransformer = None  # type: ignore[assignment, misc]
    _SBERT_IMPORTABLE = False
    logger.warning(
        "sentence-transformers not available — ARD axis will be 0.0. "
        "`pip install sentence-transformers`"
    )

_embedder_cache: Any = None


def _get_embedder(model_id: Optional[str] = None) -> Optional[Any]:
    """Lazily load and cache the MiniLM sentence embedder."""
    global _embedder_cache
    if _embedder_cache is not None:
        return _embedder_cache
    if not _SBERT_IMPORTABLE:
        return None
    from investment_research.xmaf.state_machine.nodes.sentiment_node.config import EMBEDDING_MODEL_ID

    target = model_id or EMBEDDING_MODEL_ID
    try:
        _embedder_cache = SentenceTransformer(target)
        logger.info("Sentence embedder loaded for ARD: %s", target)
    except Exception as exc:
        logger.warning("SentenceTransformer load failed (%s) — ARD = 0.0.", exc)
        _embedder_cache = None
    return _embedder_cache


# ---------------------------------------------------------------------------
# Normalisation — fixed baseline bounds (calibrated in step 15)
# ---------------------------------------------------------------------------

# Each entry: (axis_key, raw_min, raw_max)
_AXIS_BOUNDS: Dict[str, tuple[float, float]] = {
    "HD":  (0.0, 50.0),   # weighted hedges per 1 000 words
    "UM":  (0.0, 0.50),   # fraction of finite verbs
    "PD":  (0.0, 1.00),   # already a ratio ∈ [0, 1]
    "ARD": (0.0, 1.00),   # 1 − mean cosine ∈ [0, 1] by construction
    "NAR": (0.0, 1.00),   # fraction of non-answers ∈ [0, 1]
}


def _minmax_normalize(value: float, axis_key: str) -> float:
    """Clip and min-max scale a raw axis value to [0, 1]."""
    lo, hi = _AXIS_BOUNDS[axis_key]
    if hi == lo:
        return 0.0
    return max(0.0, min(1.0, (value - lo) / (hi - lo)))


# ---------------------------------------------------------------------------
# Output container
# ---------------------------------------------------------------------------


@dataclass
class DeceptionScore:
    """Full output of :func:`compute_deception_composite`."""

    ds: float
    """Continuous Deception Composite Score ∈ [0, 1]."""

    risk_level: str
    """Discrete band: 'LOW' | 'MEDIUM' | 'HIGH'."""

    s_transcript: float
    """Directional score for fusion: −(2·DS−1)·𝟙[DS > 0.33]  ∈ [−1, 0]."""

    axes_raw: Dict[str, float] = field(default_factory=dict)
    """Un-normalised axis values {HD, UM, PD, ARD, NAR}."""

    axes_normalized: Dict[str, float] = field(default_factory=dict)
    """Min-max normalised axis values used in the DS formula."""

    qa_pair_count: int = 0
    """Number of Q&A pairs that contributed to ARD / NAR computation."""


# ---------------------------------------------------------------------------
# Axis 4 — Answer Relevance Decay (ARD)
# ---------------------------------------------------------------------------


def compute_ard(
    qa_pairs: List[QAPair],
    embedder: Optional[Any] = None,
) -> float:
    """Compute Answer Relevance Decay via MiniLM cosine similarity.

    ARD = 1 − (1/|Q|) · Σ_i  cos(e(q_i), e(a_i))

    A value near 1 means executives are systematically answering a different
    question than the one posed — the quantitative signature of evasion.

    Parameters
    ----------
    qa_pairs:
        List of :class:`~segmenter.QAPair` objects from the Q&A section.
    embedder:
        Pre-loaded ``SentenceTransformer`` instance; if ``None`` the module
        attempts lazy loading.  Returns 0.0 if unavailable.

    Returns
    -------
    float
        ARD ∈ [0, 1].  Returns 0.0 when there are no pairs or no embedder.
    """
    if not qa_pairs:
        return 0.0

    if embedder is None:
        embedder = _get_embedder()
    if embedder is None:
        logger.debug("ARD: embedder unavailable — returning 0.0.")
        return 0.0

    try:
        import numpy as np

        questions = [p.question.text for p in qa_pairs]
        answers = [p.answer.text for p in qa_pairs]

        q_vecs = embedder.encode(
            questions,
            show_progress_bar=False,
            normalize_embeddings=True,
            batch_size=32,
        )
        a_vecs = embedder.encode(
            answers,
            show_progress_bar=False,
            normalize_embeddings=True,
            batch_size=32,
        )
        # Pair-wise cosine (unit-normed vectors → dot product = cosine)
        cosines = np.sum(q_vecs * a_vecs, axis=1)
        ard = float(1.0 - cosines.mean())
        return max(0.0, min(1.0, ard))

    except Exception as exc:
        logger.warning("ARD computation failed (%s) — returning 0.0.", exc)
        return 0.0


# ---------------------------------------------------------------------------
# Axis 5 — Non-Answer Ratio (NAR)
# ---------------------------------------------------------------------------


def compute_nar(qa_pairs: List[QAPair]) -> float:
    """Compute Non-Answer Ratio (pure-Python; no ML required).

    An answer is a *non-answer* if it satisfies BOTH:
      1. Contains at least one deflection template, AND
      2. Contains no recognisable numeric / financial content.

    NAR = count(non-answers) / max(1, total_answers)

    Parameters
    ----------
    qa_pairs:
        Q&A pairs from :class:`~segmenter.SegmentedTranscript`.

    Returns
    -------
    float
        NAR ∈ [0, 1].
    """
    if not qa_pairs:
        return 0.0

    non_answers = 0
    for pair in qa_pairs:
        answer_text = pair.answer.text
        if is_deflection(answer_text) and not has_numeric_content(answer_text):
            non_answers += 1

    return non_answers / len(qa_pairs)


# ---------------------------------------------------------------------------
# Full composite
# ---------------------------------------------------------------------------


def compute_deception_composite(
    transcript: SegmentedTranscript,
    nlp: Optional[Any] = None,
    embedder: Optional[Any] = None,
) -> DeceptionScore:
    """Compute the full Deception Composite Score from a segmented transcript.

    Aggregation strategy
    --------------------
    Axes HD, UM, PD are computed on the **executive answers in the Q&A section**
    only — prepared remarks are scripted and PR-sanitized, so their evasion
    signal is much weaker (architecture §1.5: "Q&A segments dominate").

    ARD and NAR by definition require Q&A pairs.

    If the transcript contains no Q&A section (e.g. a standalone press release
    or a transcript where the Q&A was not captured), all five axes default to
    0.0 → DS = 0.0 → risk_level = 'LOW' → s_transcript = 0.0.

    Parameters
    ----------
    transcript:
        Output of :func:`~segmenter.segment_transcript`.
    nlp:
        Optional pre-loaded spaCy ``Language`` object (lazy-loaded if omitted).
    embedder:
        Optional pre-loaded ``SentenceTransformer`` (lazy-loaded if omitted).

    Returns
    -------
    DeceptionScore
        Continuous DS, risk band, directional score, and per-axis breakdown.
    """
    # ── Collect executive answer text from Q&A ─────────────────────────────
    exec_answer_texts = [
        pair.answer.text
        for pair in transcript.qa_pairs
        if pair.answer.role_category == "executive"
    ]
    qa_text = " ".join(exec_answer_texts)

    # ── Axes 1-3: linguistic features ─────────────────────────────────────
    if qa_text.strip():
        axes: LinguisticAxes = compute_linguistic_axes(qa_text, nlp=nlp)
    else:
        axes = LinguisticAxes(hd=0.0, um=0.0, pd=0.0)

    # ── Axis 4: ARD ────────────────────────────────────────────────────────
    ard = compute_ard(transcript.qa_pairs, embedder=embedder)

    # ── Axis 5: NAR ────────────────────────────────────────────────────────
    nar = compute_nar(transcript.qa_pairs)

    # ── Raw axis map ───────────────────────────────────────────────────────
    axes_raw: Dict[str, float] = {
        "HD":  axes.hd,
        "UM":  axes.um,
        "PD":  axes.pd,
        "ARD": ard,
        "NAR": nar,
    }

    # ── Min-max normalise each axis to [0, 1] ─────────────────────────────
    axes_norm: Dict[str, float] = {
        k: _minmax_normalize(v, k) for k, v in axes_raw.items()
    }

    # ── DS composite ──────────────────────────────────────────────────────
    #   DS = 0.30·ARD̂ + 0.25·HD̂ + 0.20·UM̂ + 0.15·PD̂ + 0.10·NAR̂
    ds = sum(DS_AXIS_WEIGHTS[k] * axes_norm[k] for k in DS_AXIS_WEIGHTS)
    ds = max(0.0, min(1.0, ds))  # numerical guard

    # ── Risk band ─────────────────────────────────────────────────────────
    if ds >= DS_HIGH_THRESHOLD:
        risk_level = "HIGH"
    elif ds >= DS_LOW_THRESHOLD:
        risk_level = "MEDIUM"
    else:
        risk_level = "LOW"

    # ── Transcript directional score ──────────────────────────────────────
    #   s_transcript = −(2·DS − 1) · 𝟙[DS > DS_LOW_THRESHOLD]   ∈ [−1, 0]
    if ds > DS_LOW_THRESHOLD:
        s_transcript = -(2.0 * ds - 1.0)
    else:
        s_transcript = 0.0

    logger.info(
        "DeceptionScore: DS=%.3f risk=%s s_transcript=%.3f | "
        "HD=%.2f UM=%.3f PD=%.3f ARD=%.3f NAR=%.3f",
        ds,
        risk_level,
        s_transcript,
        axes.hd,
        axes.um,
        axes.pd,
        ard,
        nar,
    )

    return DeceptionScore(
        ds=ds,
        risk_level=risk_level,
        s_transcript=s_transcript,
        axes_raw=axes_raw,
        axes_normalized=axes_norm,
        qa_pair_count=len(transcript.qa_pairs),
    )
