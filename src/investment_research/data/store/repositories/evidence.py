"""PIT company-evidence repository and stored-signal adapter input."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import date, datetime

from sqlalchemy import Engine, select

from investment_research.data.store.base import ensure_utc
from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import (
    Announcement,
    CompanyDocument,
    CorporateAction,
    CreditRating,
    Transcript,
)
from investment_research.data.store.records import EvidenceRecord


def stable_evidence_id(*parts: object) -> str:
    return hashlib.sha256("|".join(str(part or "") for part in parts).encode("utf-8")).hexdigest()


def _coerce_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _coerce_float(value: object) -> float | None:
    try:
        return float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


class EvidenceRepository:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    def upsert(self, records: Iterable[EvidenceRecord]) -> int:
        changed = 0
        with session_scope(self.engine) as session:
            for item in records:
                kind = item.kind.strip().lower()
                symbol = item.symbol.strip().upper().removesuffix(".NS")
                identifier = item.id or stable_evidence_id(
                    symbol, kind, item.canonical_url, item.title, item.published_at.isoformat()
                )
                provenance = item.provenance()
                if kind in {"announcement", "news"}:
                    row = session.get(Announcement, identifier)
                    values = {
                        "symbol": symbol, "category": item.category or kind,
                        "published_at": ensure_utc(item.published_at),
                        "first_seen_at": ensure_utc(item.first_seen_at), "title": item.title,
                        "body": item.body, "canonical_url": item.canonical_url, **provenance,
                    }
                    model = Announcement
                elif kind == "transcript":
                    row = session.get(Transcript, identifier)
                    values = {
                        "symbol": symbol, "call_date": item.call_date or item.published_at.date(),
                        "published_at": ensure_utc(item.published_at),
                        "first_seen_at": ensure_utc(item.first_seen_at), "title": item.title,
                        "canonical_url": item.canonical_url,
                        "content_hash": stable_evidence_id(item.body), "text": item.body,
                        "speakers": list(item.speakers), **provenance,
                    }
                    model = Transcript
                elif kind == "document":
                    row = session.get(CompanyDocument, identifier)
                    details = item.details
                    values = {
                        "symbol": symbol, "document_type": item.category or "document",
                        "published_at": ensure_utc(item.published_at),
                        "first_seen_at": ensure_utc(item.first_seen_at), "title": item.title,
                        "canonical_url": item.canonical_url,
                        "content_hash": str(details.get("content_hash") or stable_evidence_id(item.body, item.canonical_url)),
                        "local_path": details.get("local_path"),
                        "extraction_status": details.get("extraction_status", "complete" if item.body else "pending"),
                        "extracted_text": item.body, **provenance,
                    }
                    model = CompanyDocument
                elif kind == "credit_rating":
                    row = session.get(CreditRating, identifier)
                    details = item.details
                    values = {
                        "symbol": symbol, "agency": str(details.get("agency") or ""),
                        "rating_date": item.call_date or item.published_at.date(),
                        "rating": str(details.get("rating") or item.title),
                        "outlook": details.get("outlook"), "instrument": str(details.get("instrument") or ""),
                        "canonical_url": item.canonical_url, "details": dict(details), **provenance,
                    }
                    model = CreditRating
                elif kind == "corporate_action":
                    row = session.get(CorporateAction, identifier)
                    details = item.details
                    record_date = _coerce_date(details.get("record_date") or details.get("recordDate"))
                    announcement_date = _coerce_date(
                        details.get("announcement_date") or details.get("announcementDate")
                        or details.get("dateOfAnnouncement")
                    )
                    value = _coerce_float(details.get("value"))
                    values = {
                        "symbol": symbol, "action_type": item.category or str(details.get("action_type") or "other"),
                        "ex_date": item.call_date,
                        "record_date": record_date,
                        "announcement_date": announcement_date,
                        "value": value,
                        "ratio": details.get("ratio"), "currency": details.get("currency"),
                        "title": item.title, "canonical_url": item.canonical_url,
                        "details": dict(details), **provenance,
                    }
                    model = CorporateAction
                else:
                    raise ValueError(f"unsupported evidence kind: {item.kind}")

                if row is None:
                    session.add(model(id=identifier, **values)); changed += 1
                elif any(getattr(row, name) != value for name, value in values.items()):
                    for name, value in values.items(): setattr(row, name, value)
                    changed += 1
        return changed

    def signals(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        known_by: datetime,
    ) -> list[EvidenceRecord]:
        normalized = symbol.strip().upper().removesuffix(".NS")
        start_at, end_at, boundary = ensure_utc(start), ensure_utc(end), ensure_utc(known_by)
        records: list[EvidenceRecord] = []
        with session_scope(self.engine) as session:
            announcements = session.scalars(
                select(Announcement).where(
                    Announcement.symbol == normalized,
                    Announcement.published_at >= start_at,
                    Announcement.published_at <= end_at,
                    Announcement.available_at <= boundary,
                )
            )
            for row in announcements:
                records.append(EvidenceRecord(
                    id=row.id, symbol=row.symbol,
                    kind="news" if row.category == "news" else "announcement",
                    category=row.category, published_at=row.published_at,
                    first_seen_at=row.first_seen_at, title=row.title, body=row.body,
                    canonical_url=row.canonical_url, source=row.source,
                    source_record_id=row.source_record_id, fetched_at=row.fetched_at,
                    available_at=row.available_at, raw_payload_id=row.raw_payload_id,
                    parser_version=row.parser_version, parse_warnings=tuple(row.parse_warnings or ()),
                ))
            transcripts = session.scalars(
                select(Transcript).where(
                    Transcript.symbol == normalized,
                    Transcript.published_at >= start_at,
                    Transcript.published_at <= end_at,
                    Transcript.available_at <= boundary,
                )
            )
            for row in transcripts:
                records.append(EvidenceRecord(
                    id=row.id, symbol=row.symbol, kind="transcript", call_date=row.call_date,
                    published_at=row.published_at or row.available_at, first_seen_at=row.first_seen_at,
                    title=row.title, body=row.text, canonical_url=row.canonical_url,
                    speakers=tuple(row.speakers or ()), source=row.source,
                    source_record_id=row.source_record_id, fetched_at=row.fetched_at,
                    available_at=row.available_at, raw_payload_id=row.raw_payload_id,
                    parser_version=row.parser_version, parse_warnings=tuple(row.parse_warnings or ()),
                ))
        records.sort(key=lambda item: (item.published_at, item.id))
        return records


__all__ = ["EvidenceRepository", "stable_evidence_id"]
