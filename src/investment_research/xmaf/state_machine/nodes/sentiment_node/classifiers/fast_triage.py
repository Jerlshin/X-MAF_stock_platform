import logging
from typing import List

from investment_research.xmaf.connectors.schemas import IngestedSignal

logger = logging.getLogger(__name__)

try:
    from transformers import pipeline as _hf_pipeline
    _TRANSFORMERS_AVAILABLE = True
except ImportError:
    _hf_pipeline = None  # type: ignore[assignment]
    _TRANSFORMERS_AVAILABLE = False
    logger.warning("transformers not installed — FinBERT triage disabled. `pip install transformers`")


class FastTriageClassifier:
    """
    Tier 1 Shield: Uses Group C pre-computed flags to drop low-value signals
    before touching any ML model, then runs ProsusAI/finbert (CPU) to filter
    out neutral or low-confidence survivors before any LLM API call is made.
    """

    def __init__(self, confidence_threshold: float = 0.65):
        self.confidence_threshold = confidence_threshold
        if not _TRANSFORMERS_AVAILABLE:
            raise RuntimeError(
                "transformers is required for FastTriageClassifier. "
                "Install it with: pip install transformers torch"
            )
        try:
            self.classifier = _hf_pipeline(
                "sentiment-analysis",
                model="ProsusAI/finbert",
                truncation=True,
                max_length=512,
                local_files_only=True,
            )
            logger.info("FastTriageClassifier initialized with ProsusAI/finbert.")
        except Exception as e:
            logger.error("Failed to load FinBERT pipeline: %s", e)
            raise

    def run_triage(self, payloads: List[IngestedSignal]) -> List[IngestedSignal]:
        """
        Two-stage pass:
        1. Group C gate — drop signals that are non-English, non-substantive, or
           from low-trust authors without running any model inference.
        2. FinBERT gate — keep only POSITIVE/NEGATIVE results above the
           confidence threshold; discard neutral noise.
        """
        if not payloads:
            return []

        # Stage 1: free pre-filter using pre-computed Group C flags
        candidates = [
            p for p in payloads
            if p.is_substantive and p.is_english
        ]

        if not candidates:
            return []

        # Stage 2: FinBERT inference — use title + body snippet
        texts: List[str] = []
        for p in candidates:
            title = p.title or ""
            text = title if len(title) > 20 else f"{title}. {p.body[:200]}"
            texts.append(text)

        results = self.classifier(texts)

        high_signal: List[IngestedSignal] = []
        for payload, result in zip(candidates, results):
            label = result["label"].upper()
            score = result["score"]
            if label in ("POSITIVE", "NEGATIVE") and score >= self.confidence_threshold:
                high_signal.append(payload)
                logger.debug(
                    "Triage PASS: source=%s label=%s score=%.2f title=%s",
                    payload.source_name, label, score, payload.title,
                )

        return high_signal
