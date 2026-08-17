"""Read-only feeder for stored IndianAPI news and transcripts."""

from __future__ import annotations

from investment_research.data.reference.aliases import CompanyAliasStore
from investment_research.data.evidence.store import DEFAULT_NEWS_DB_PATH
from investment_research.data.store.repositories.evidence import EvidenceRepository
from investment_research.data.acquisition.feeds.feeders.base import BaseFeeder
from investment_research.contracts.evidence import (
    ContentType,
    IngestedSignal,
    IngestionRequest,
    contains_financial_keywords,
    is_substantive,
    looks_english,
)


class IndiaStoredEvidenceFeeder(BaseFeeder):
    source_name = "indianapi_store"

    _INDEX_OR_LISTICLE_TOKENS = (
        "market wrap",
        "nifty",
        "sensex",
        "stocks to watch",
        "top stocks",
        "stock market today",
        "market live",
    )
    _FILING_CATEGORY_TOKENS = (
        "announcement",
        "result",
        "earnings",
        "financial",
        "board",
        "dividend",
        "filing",
    )

    def __init__(
        self,
        repository: EvidenceRepository | None = None,
        *,
        alias_store: CompanyAliasStore | None = None,
    ) -> None:
        self.repository = repository or EvidenceRepository()
        self.alias_store = alias_store or CompanyAliasStore(DEFAULT_NEWS_DB_PATH)
        self.last_entity_gate_report: dict[str, object] = {
            "screened": 0,
            "accepted": 0,
            "discard_reasons": {},
        }

    def safe_fetch(self, request: IngestionRequest) -> list[IngestedSignal]:
        signals = super().safe_fetch(request)
        status = dict(getattr(self, "last_fetch_status", {}) or {})
        status["entity_gate"] = dict(self.last_entity_gate_report)
        self.last_fetch_status = status
        return signals

    def _fetch(self, request: IngestionRequest) -> list[IngestedSignal]:
        records = self.repository.signals(
            request.ticker, request.window_start, request.window_end, known_by=request.as_of,
        )
        signals: list[IngestedSignal] = []
        company = self.alias_store.resolve(request.ticker, market="INDIA")
        discard_reasons: dict[str, int] = {}
        for item in records:
            transcript = item.kind == "transcript"
            text = " ".join(part for part in (item.title, item.body) if part)
            financial = contains_financial_keywords(text)
            category = str(item.category or item.kind or "").strip().lower()
            is_filing = item.kind == "announcement" and any(
                token in category for token in self._FILING_CATEGORY_TOKENS
            )
            headline_match = self.alias_store.match_entity(
                company,
                item.title,
                contains_financial_keywords=financial,
            )
            entity_match = self.alias_store.match_entity(
                company,
                text,
                contains_financial_keywords=financial,
            )
            index_or_listicle = any(
                token in str(item.title or "").lower()
                for token in self._INDEX_OR_LISTICLE_TOKENS
            )
            if not transcript and not is_filing:
                if not entity_match.matched:
                    discard_reasons["entity_mismatch"] = (
                        discard_reasons.get("entity_mismatch", 0) + 1
                    )
                    continue
                if index_or_listicle and not headline_match.matched:
                    discard_reasons["index_or_listicle_low_salience"] = (
                        discard_reasons.get("index_or_listicle_low_salience", 0) + 1
                    )
                    continue
            if transcript:
                salience, credibility = 0.95, 0.85
            elif is_filing:
                salience, credibility = 1.0, 0.88
            elif headline_match.matched:
                salience, credibility = 0.90, 0.76
            else:
                salience, credibility = 0.60, 0.70
            signals.append(IngestedSignal(
                # Keep the repository feeder name for health/status reporting,
                # but preserve the original provider on each evidence item.
                source_id=item.id, source_name=item.source or self.source_name,
                content_type=ContentType.CORPORATE_TRANSCRIPT if transcript else ContentType.NEWS_SHORT,
                tickers=[request.ticker], published_at=item.published_at,
                ingested_at=item.first_seen_at, canonical_url=item.canonical_url,
                title=item.title or None, body=item.body,
                salience=salience,
                source_credibility=credibility,
                is_ticker_resolved=bool(transcript or is_filing or entity_match.matched),
                is_english=looks_english(text),
                is_substantive=is_substantive(item.body),
                contains_financial_keywords=financial,
            ))
        self.last_entity_gate_report = {
            "screened": len(records),
            "accepted": len(signals),
            "discard_reasons": dict(sorted(discard_reasons.items())),
        }
        return signals


__all__ = ["IndiaStoredEvidenceFeeder"]
