"""
Tier 1 — FinBERT triage + near-duplicate headline collapse.

Responsibilities (§1.3 of the architecture):
1. Score each :class:`IngestedSignal` with ``ProsusAI/finbert`` (CPU).
2. Apply asymmetric per-modality confidence thresholds:
       τ_finbert^news   = 0.60
       τ_finbert^social = 0.75
   Signals with a NEUTRAL verdict or confidence below τ are dropped.
3. Annotate every survivor with its ``(finbert_label, finbert_conf)`` tuple
   so Tier 2 calibrates against the cheap classifier rather than re-deriving
   polarity blind.
4. Collapse near-duplicate headlines via single-link cosine clustering on
   ``all-MiniLM-L6-v2`` embeddings at threshold ≥ 0.92, keeping the
   highest-``source_credibility`` representative from each cluster.

Output: ``List[AnnotatedSignal]``, a lightweight dataclass that pairs an
:class:`IngestedSignal` with its FinBERT annotation.  This is what Tier 2
consumes — it never reaches into the raw signal list again.

Graceful degradation invariant:
    If PyTorch/transformers or sentence-transformers is unavailable or raises
    at any point, the tier logs a WARNING and returns the input signals
    annotated with ``finbert_label="UNK"``, ``finbert_conf=0.0`` (FinBERT
    absent) or skips dedup (MiniLM absent).  The pipeline is never blocked.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Dict, List, Literal, Optional

from investment_research.xmaf.connectors.schemas import ContentType, IngestedSignal
from investment_research.xmaf.state_machine.nodes.sentiment_node.config import (
    DUP_COSINE_THRESHOLD,
    EMBEDDING_MODEL_ID,
    FINBERT_MODEL_ID,
    FINBERT_THRESHOLD_NEWS,
    FINBERT_THRESHOLD_SOCIAL,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional heavy dependencies — guarded at import time
# ---------------------------------------------------------------------------

try:
    from transformers import pipeline as _hf_pipeline  # type: ignore[import-untyped]

    _TRANSFORMERS_OK = True
except Exception:  # ImportError or any torch-level error
    _hf_pipeline = None  # type: ignore[assignment]
    _TRANSFORMERS_OK = False
    logger.warning(
        "transformers/torch not available — FinBERT triage disabled. "
        "Tier 1 will pass signals through un-scored. "
        "`pip install transformers torch`"
    )

try:
    from sentence_transformers import SentenceTransformer  # type: ignore[import-untyped]

    _SBERT_OK = True
except Exception:
    SentenceTransformer = None  # type: ignore[assignment, misc]
    _SBERT_OK = False
    logger.warning(
        "sentence-transformers not available — near-duplicate collapse disabled. "
        "`pip install sentence-transformers`"
    )

# ---------------------------------------------------------------------------
# Public annotated wrapper
# ---------------------------------------------------------------------------

FinBERTLabel = Literal["POS", "NEG", "UNK"]
"""
UNK is emitted only when FinBERT is unavailable.  It propagates downstream
so Tier 2 knows the prior is absent and must not reference it in the prompt.
"""


@dataclass(frozen=True)
class AnnotatedSignal:
    """An :class:`IngestedSignal` with its Tier 1 FinBERT annotation.

    ``finbert_label`` is ``'POS'`` or ``'NEG'`` for scored survivors,
    ``'UNK'`` when FinBERT was unavailable and the signal passed through
    un-scored (graceful-degradation path).

    Tier 2 formats this as:
        ``[finbert=NEG 0.81 | cred=0.85 | salience=0.74] (alpaca) "headline" :: snippet``
    """

    signal: IngestedSignal
    finbert_label: FinBERTLabel = "UNK"
    finbert_conf: float = 0.0

    def tier2_context_line(self, index: int) -> str:
        """Render the structured context line Tier 2 injects into its prompt."""
        label_part = (
            f"finbert={self.finbert_label} {self.finbert_conf:.2f}"
            if self.finbert_label != "UNK"
            else "finbert=UNK"
        )
        title = (self.signal.title or "").strip()
        snippet = self.signal.body[:120].replace("\n", " ")
        return (
            f"[{index}] [{label_part} | cred={self.signal.source_credibility:.2f}"
            f" | salience={self.signal.salience:.2f}]"
            f" ({self.signal.source_name}) \"{title}\" :: {snippet}"
        )


# ---------------------------------------------------------------------------
# Module-level lazy model handles
# ---------------------------------------------------------------------------

_finbert_pipeline = None
_embedder = None


def _get_finbert():
    """Lazily load the FinBERT pipeline once and cache it."""
    global _finbert_pipeline
    if _finbert_pipeline is not None:
        return _finbert_pipeline
    if not _TRANSFORMERS_OK:
        return None
    try:
        _finbert_pipeline = _hf_pipeline(
            "sentiment-analysis",
            model=FINBERT_MODEL_ID,
            truncation=True,
            max_length=512,
            device=-1,  # CPU
            local_files_only=True,
        )
        logger.info("FinBERT pipeline loaded: %s", FINBERT_MODEL_ID)
    except Exception as exc:
        logger.warning("FinBERT load failed (%s) — triage disabled.", exc)
        _finbert_pipeline = None
    return _finbert_pipeline


def _get_embedder():
    """Lazily load the MiniLM sentence embedder once and cache it."""
    global _embedder
    if _embedder is not None:
        return _embedder
    if not _SBERT_OK:
        return None
    try:
        _embedder = SentenceTransformer(
            EMBEDDING_MODEL_ID,
            local_files_only=True,
        )
        logger.info("Sentence embedder loaded: %s", EMBEDDING_MODEL_ID)
    except Exception as exc:
        logger.warning("SentenceTransformer load failed (%s) — dedup disabled.", exc)
        _embedder = None
    return _embedder


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_LABEL_MAP: Dict[str, FinBERTLabel] = {
    "positive": "POS",
    "negative": "NEG",
    "neutral": "NEUTRAL",  # sentinel — never reaches AnnotatedSignal
}


def _input_text(signal: IngestedSignal) -> str:
    """Compose the text FinBERT and the embedder see: title + body snippet."""
    title = (signal.title or "").strip()
    if len(title) > 20:
        return title
    body_snippet = signal.body[:200].strip()
    return f"{title}. {body_snippet}" if title else body_snippet


def _union_find_clusters(n: int, pairs: List[tuple[int, int]]) -> Dict[int, List[int]]:
    """Union-find: return {root: [member_indices]} for single-link clusters."""
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j in pairs:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj

    clusters: Dict[int, List[int]] = {}
    for i in range(n):
        clusters.setdefault(find(i), []).append(i)
    return clusters


def _deduplicate(
    annotated: List[AnnotatedSignal],
    threshold: float,
) -> List[AnnotatedSignal]:
    """Collapse near-duplicate headlines; keep highest-credibility member."""
    if len(annotated) <= 1:
        return annotated

    embedder = _get_embedder()
    if embedder is None:
        logger.debug("Near-dup collapse skipped — embedder unavailable.")
        return annotated

    try:
        import numpy as np

        texts = [_input_text(a.signal) for a in annotated]
        vecs = embedder.encode(
            texts,
            show_progress_bar=False,
            normalize_embeddings=True,  # unit norm → dot product = cosine
            batch_size=64,
        )
        # Pairwise cosine similarity via matrix multiply (already unit-normed)
        sim: "np.ndarray" = vecs @ vecs.T  # shape (N, N)

        pairs = [
            (i, j)
            for i in range(len(annotated))
            for j in range(i + 1, len(annotated))
            if float(sim[i, j]) >= threshold
        ]

        clusters = _union_find_clusters(len(annotated), pairs)

        survivors: List[AnnotatedSignal] = []
        n_collapsed = 0
        for indices in clusters.values():
            best = max(indices, key=lambda i: annotated[i].signal.source_credibility)
            survivors.append(annotated[best])
            n_collapsed += len(indices) - 1

        if n_collapsed:
            logger.info(
                "Near-dup collapse: %d duplicate(s) removed, %d survivors.",
                n_collapsed,
                len(survivors),
            )
        return survivors

    except Exception as exc:
        logger.warning("Near-dup collapse failed (%s) — returning un-deduped list.", exc)
        return annotated


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

_MODALITY_THRESHOLD: Dict[str, float] = {
    "news": FINBERT_THRESHOLD_NEWS,
    "social": FINBERT_THRESHOLD_SOCIAL,
}


def apply_tier1_finbert(
    signals: List[IngestedSignal],
    modality: Literal["news", "social"],
    threshold: Optional[float] = None,
    enable_dedup: bool = True,
    dedup_threshold: float = DUP_COSINE_THRESHOLD,
) -> List[AnnotatedSignal]:
    """Run FinBERT triage + near-duplicate collapse on a homogeneous modality list.

    Parameters
    ----------
    signals:
        All signals for one modality (news **or** social), already Tier-0-gated.
        Transcripts must not be passed here — they belong to the transcript
        side-channel.
    modality:
        ``"news"`` or ``"social"`` — selects the asymmetric τ_finbert threshold.
    threshold:
        Override the per-modality threshold if you need a non-default value
        (e.g., during calibration).  ``None`` → use the config default.
    enable_dedup:
        Set ``False`` to skip near-duplicate collapse (useful in unit tests).
    dedup_threshold:
        Cosine similarity floor for the near-dup clustering step.  Defaults to
        ``DUP_COSINE_THRESHOLD`` (0.92 per the architecture).

    Returns
    -------
    List[AnnotatedSignal]
        Survivors with their ``(finbert_label, finbert_conf)`` annotation.
        In degraded mode (FinBERT absent) returns all inputs annotated with
        ``finbert_label="UNK"`` so the pipeline never stalls.
    """
    if not signals:
        return []

    tau = threshold if threshold is not None else _MODALITY_THRESHOLD[modality]
    finbert = _get_finbert()

    # ── Graceful-degradation path: FinBERT unavailable ───────────────────────
    if finbert is None:
        logger.warning(
            "Tier 1 [%s]: FinBERT unavailable — passing %d signals through un-triaged.",
            modality,
            len(signals),
        )
        annotated = [AnnotatedSignal(signal=s) for s in signals]
        if enable_dedup:
            annotated = _deduplicate(annotated, dedup_threshold)
        return annotated

    # ── FinBERT inference ─────────────────────────────────────────────────────
    texts = [_input_text(s) for s in signals]

    try:
        raw_results = finbert(texts)
    except Exception as exc:
        logger.warning(
            "Tier 1 [%s]: FinBERT inference failed (%s) — passing %d signals through.",
            modality,
            exc,
            len(signals),
        )
        annotated = [AnnotatedSignal(signal=s) for s in signals]
        if enable_dedup:
            annotated = _deduplicate(annotated, dedup_threshold)
        return annotated

    # ── Threshold filter + annotation ────────────────────────────────────────
    annotated: List[AnnotatedSignal] = []
    n_neutral = 0
    n_low_conf = 0

    for signal, result in zip(signals, raw_results):
        raw_label: str = result["label"].lower()
        conf: float = float(result["score"])
        mapped: str = _LABEL_MAP.get(raw_label, "neutral")

        if mapped == "NEUTRAL":
            n_neutral += 1
            logger.debug(
                "Tier1 DROP [neutral]: %s (conf=%.2f)", signal.source_id, conf
            )
            continue

        if conf < tau:
            n_low_conf += 1
            logger.debug(
                "Tier1 DROP [low_conf=%.2f < τ=%.2f]: %s label=%s",
                conf,
                tau,
                signal.source_id,
                mapped,
            )
            continue

        annotated.append(
            AnnotatedSignal(
                signal=signal,
                finbert_label=mapped,  # type: ignore[arg-type]
                finbert_conf=conf,
            )
        )
        logger.debug(
            "Tier1 PASS [%s conf=%.2f]: %s",
            mapped,
            conf,
            signal.source_id,
        )

    logger.info(
        "Tier 1 [%s]: %d in → %d neutral dropped, %d low-conf dropped, %d annotated survivors.",
        modality,
        len(signals),
        n_neutral,
        n_low_conf,
        len(annotated),
    )

    # ── Near-duplicate collapse ───────────────────────────────────────────────
    if enable_dedup and len(annotated) > 1:
        annotated = _deduplicate(annotated, dedup_threshold)

    return annotated
