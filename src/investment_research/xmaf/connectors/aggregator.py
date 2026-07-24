import hashlib
import logging
import re
from collections import defaultdict
from typing import Dict, List, Optional

from investment_research.xmaf.connectors.schemas import ContentType, IngestedSignal, IngestionRequest
from .feeders import (
    AlpacaNewsFeeder,
    ExaNewsFeeder,
    FMPTranscriptFeeder,
    RedditSocialFeeder,
    YFinanceNewsFeeder,
)
from .feeders.base import BaseFeeder

logger = logging.getLogger(__name__)

_WHITESPACE = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^a-z0-9 ]+")


class UnifiedDataFeeder:
    """
    Orchestrates ingestion across all data sources and returns a deduplicated,
    time-sorted stream of universal ``IngestedSignal`` objects.

    Any downstream node (Sentiment, Technical, Fundamental, Regime) consumes
    this single stream. Group A weights and Group C flags are computed at the
    adapter stage, so the aggregator's only jobs are orchestration, dedup, and
    ordering — it performs no analysis.

    Feeder ordering is premium-first: when the same headline appears in both
    Alpaca and YFinance, the Alpaca signal (richer body, higher credibility)
    is the one kept.
    """

    def __init__(self, feeders: Optional[List[BaseFeeder]] = None) -> None:
        self._feeders: List[BaseFeeder] = list(feeders) if feeders is not None else [
            AlpacaNewsFeeder(),
            YFinanceNewsFeeder(),
            ExaNewsFeeder(),
            RedditSocialFeeder(),
            FMPTranscriptFeeder(),
        ]
        self.last_source_status: Dict[str, dict] = {}

    @staticmethod
    def _market_for_ticker(ticker: str) -> str:
        normalized = ticker.upper().strip()
        return "INDIA" if normalized.endswith((".NS", ".BO")) else "US"

    def fetch_all(self, request: IngestionRequest) -> List[IngestedSignal]:
        raw_stream: List[IngestedSignal] = []
        self.last_source_status = {}
        market = self._market_for_ticker(request.ticker)
        for feeder in self._feeders:
            # Alpaca's news API and the configured FMP transcript endpoint are
            # US-symbol scoped. Avoid predictable invalid calls for NSE/BSE
            # tickers while retaining Yahoo, EXA, and Reddit coverage.
            if market == "INDIA" and feeder.source_name in {"alpaca", "fmp"}:
                self.last_source_status[feeder.source_name] = {
                    "status": "skipped",
                    "count": 0,
                    "reason": "market_not_supported_for_india_symbol",
                }
                continue
            # safe_fetch never raises — a dead source degrades to [].
            payloads = feeder.safe_fetch(request)
            raw_stream.extend(payloads)
            status = getattr(feeder, "last_fetch_status", None) or {
                "status": "loaded" if payloads else "empty",
                "count": len(payloads),
                "reason": "",
            }
            self.last_source_status[feeder.source_name] = dict(status)

        logger.info(
            "UnifiedDataFeeder: %d raw signals before dedup for %s.",
            len(raw_stream), request.ticker,
        )

        unique = self._deduplicate(raw_stream)

        logger.info(
            "UnifiedDataFeeder: %d unique signals after dedup for %s.",
            len(unique), request.ticker,
        )

        # Recency-first; salience is the secondary key for stable, useful ordering.
        unique.sort(key=lambda s: (s.published_at, s.salience), reverse=True)
        return unique

    def partition_by_modality(
        self, signals: List[IngestedSignal]
    ) -> Dict[str, List[IngestedSignal]]:
        """Group a stream by content_type so each node taps only what it needs."""
        buckets: Dict[str, List[IngestedSignal]] = defaultdict(list)
        for sig in signals:
            ct = sig.content_type.value if isinstance(sig.content_type, ContentType) else sig.content_type
            buckets[ct].append(sig)
        return dict(buckets)

    # ------------------------------------------------------------------ dedup

    @classmethod
    def _deduplicate(cls, stream: List[IngestedSignal]) -> List[IngestedSignal]:
        """
        Two-level dedup, first-occurrence-wins (premium-first ordering):
          1. exact: (source_name, source_id) — same record pulled twice.
          2. cross-source: (normalized_title_hash, content_type) — same story
             from different providers (e.g. Alpaca vs Yahoo).
        Transcript segments share a title prefix but differ by source_id and
        body, so they are keyed on a body hash to avoid collapsing turns.
        """
        seen_ids: set = set()
        seen_content: set = set()
        unique: List[IngestedSignal] = []

        for sig in stream:
            id_key = (sig.source_name, sig.source_id)
            if id_key in seen_ids:
                continue

            if sig.content_type == ContentType.CORPORATE_TRANSCRIPT.value or \
               sig.content_type == ContentType.CORPORATE_TRANSCRIPT:
                content_key = ("transcript", cls._hash(sig.body[:512]))
            else:
                content_key = (sig.content_type, cls._normalized_title_hash(sig.title or sig.body))

            if content_key in seen_content:
                continue

            seen_ids.add(id_key)
            seen_content.add(content_key)
            unique.append(sig)

        return unique

    @staticmethod
    def _normalized_title_hash(title: str) -> str:
        norm = _WHITESPACE.sub(" ", _NON_ALNUM.sub(" ", title.lower())).strip()
        return hashlib.sha1(norm.encode("utf-8")).hexdigest()

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8")).hexdigest()
