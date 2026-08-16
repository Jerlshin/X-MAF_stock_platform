"""Persist validated supplementary web news into the India evidence store."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from investment_research.data.store.base import ensure_utc
from investment_research.data.store.records import EvidenceRecord
from investment_research.data.store.repositories.evidence import (
    EvidenceRepository,
    stable_evidence_id,
)
from investment_research.contracts.evidence import (
    ContentType,
    IngestedSignal,
    IngestionRequest,
)


_TRACKING_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid"}


def _canonical_url_key(value: str) -> str:
    """Normalize a URL enough to deduplicate official and web-source copies."""

    parsed = urlsplit(str(value or "").strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    query = [
        (key, item)
        for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_KEYS
    ]
    netloc = parsed.hostname.lower()
    if parsed.port and not (
        parsed.scheme.lower() == "http" and parsed.port == 80
        or parsed.scheme.lower() == "https" and parsed.port == 443
    ):
        netloc = f"{netloc}:{parsed.port}"
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.lower(), netloc, path, urlencode(sorted(query)), ""))


@dataclass(frozen=True)
class WebEvidenceTickerStatus:
    status: str
    fetched: int = 0
    persisted: int = 0
    duplicates: int = 0
    rejected: int = 0
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "fetched": self.fetched,
            "persisted": self.persisted,
            "duplicates": self.duplicates,
            "rejected": self.rejected,
            "reason": self.reason,
        }


class IndiaWebEvidenceIngestor:
    """Run Exa before the graph and copy accepted news into normalized storage."""

    def __init__(self, *, repository: EvidenceRepository | None = None, feeder: Any | None = None) -> None:
        self.repository = repository or EvidenceRepository()
        if feeder is None:
            from investment_research.data.acquisition.feeds.feeders.exa import ExaNewsFeeder

            feeder = ExaNewsFeeder(enabled=True)
        self.feeder = feeder

    @staticmethod
    def _acceptable(signal: IngestedSignal, ticker: str, as_of: datetime) -> bool:
        return bool(
            signal.source_name.strip().lower() == "exa"
            and signal.content_type == ContentType.NEWS_SHORT.value
            and ticker in signal.tickers
            and signal.published_at <= as_of
            and signal.is_ticker_resolved
            and signal.is_english
            and signal.is_substantive
            and _canonical_url_key(signal.canonical_url)
        )

    @staticmethod
    def _record(signal: IngestedSignal, ticker: str, url_key: str) -> EvidenceRecord:
        first_seen = ensure_utc(signal.ingested_at)
        symbol = ticker.removesuffix(".NS")
        return EvidenceRecord(
            id=stable_evidence_id(symbol, "news", url_key),
            symbol=symbol,
            kind="news",
            category="news",
            published_at=ensure_utc(signal.published_at),
            first_seen_at=first_seen,
            title=signal.title or "",
            body=signal.body,
            canonical_url=url_key,
            source="exa",
            source_record_id=signal.source_id,
            fetched_at=first_seen,
            available_at=first_seen,
            parser_version="exa_normalized_v1",
        )

    def refresh(
        self,
        tickers: Iterable[str],
        *,
        as_of: datetime,
        lookback_days: int = 14,
    ) -> dict[str, WebEvidenceTickerStatus]:
        boundary = ensure_utc(as_of)
        statuses: dict[str, WebEvidenceTickerStatus] = {}
        for raw_ticker in tickers:
            ticker = raw_ticker.strip().upper()
            if not ticker.endswith(".NS"):
                ticker = f"{ticker}.NS"
            request = IngestionRequest(ticker=ticker, as_of=boundary, lookback_days=lookback_days)
            signals = list(self.feeder.safe_fetch(request))
            feeder_status = dict(getattr(self.feeder, "last_fetch_status", {}) or {})
            existing = self.repository.signals(
                ticker,
                request.window_start,
                request.window_end,
                known_by=boundary,
            )
            known_urls = {
                key for item in existing if (key := _canonical_url_key(item.canonical_url))
            }
            records: list[EvidenceRecord] = []
            duplicates = rejected = 0
            for signal in signals:
                if not self._acceptable(signal, ticker, boundary):
                    rejected += 1
                    continue
                url_key = _canonical_url_key(signal.canonical_url)
                if url_key in known_urls:
                    duplicates += 1
                    continue
                known_urls.add(url_key)
                records.append(self._record(signal, ticker, url_key))
            persisted = self.repository.upsert(records)
            source_status = str(feeder_status.get("status") or ("loaded" if signals else "empty"))
            statuses[ticker] = WebEvidenceTickerStatus(
                status=("loaded" if records or duplicates else source_status),
                fetched=len(signals),
                persisted=persisted,
                duplicates=duplicates,
                rejected=rejected,
                reason=str(feeder_status.get("reason") or ""),
            )
        return statuses


__all__ = ["IndiaWebEvidenceIngestor", "WebEvidenceTickerStatus"]
