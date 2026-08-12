"""Read-only feeder for stored IndianAPI news and transcripts."""

from __future__ import annotations

from investment_research.data.store.repositories.evidence import EvidenceRepository
from investment_research.xmaf.connectors.feeders.base import BaseFeeder
from investment_research.xmaf.connectors.schemas import (
    ContentType,
    IngestedSignal,
    IngestionRequest,
    contains_financial_keywords,
    is_substantive,
    looks_english,
)


class IndiaStoredEvidenceFeeder(BaseFeeder):
    source_name = "indianapi_store"

    def __init__(self, repository: EvidenceRepository | None = None) -> None:
        self.repository = repository or EvidenceRepository()

    def _fetch(self, request: IngestionRequest) -> list[IngestedSignal]:
        records = self.repository.signals(
            request.ticker, request.window_start, request.window_end, known_by=request.as_of,
        )
        signals: list[IngestedSignal] = []
        for item in records:
            transcript = item.kind == "transcript"
            text = " ".join(part for part in (item.title, item.body) if part)
            signals.append(IngestedSignal(
                # Keep the repository feeder name for health/status reporting,
                # but preserve the original provider on each evidence item.
                source_id=item.id, source_name=item.source or self.source_name,
                content_type=ContentType.CORPORATE_TRANSCRIPT if transcript else ContentType.NEWS_SHORT,
                tickers=[request.ticker], published_at=item.published_at,
                ingested_at=item.first_seen_at, canonical_url=item.canonical_url,
                title=item.title or None, body=item.body,
                salience=0.85 if transcript else 0.7,
                source_credibility=0.82 if item.kind == "announcement" else 0.72,
                is_ticker_resolved=True, is_english=looks_english(text),
                is_substantive=is_substantive(item.body),
                contains_financial_keywords=contains_financial_keywords(text),
            ))
        return signals


__all__ = ["IndiaStoredEvidenceFeeder"]
