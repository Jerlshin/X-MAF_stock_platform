import logging
import os
import re
from datetime import datetime, timezone
from typing import List, Optional, Tuple

import requests

from investment_research.xmaf.connectors.schemas import (
    ContentType,
    IngestedSignal,
    IngestionRequest,
    contains_financial_keywords,
    is_substantive,
    looks_english,
)
from .base import BaseFeeder

logger = logging.getLogger(__name__)

_FMP_TRANSCRIPTS_URL = "https://financialmodelingprep.com/stable/earning-call-transcript"

# Matches a speaker label at a line/segment boundary: a capitalized name of
# 1-5 tokens (allowing initials, hyphens, apostrophes), optionally followed by
# an inline "- Role" / "-- Role" (FMP's most common format), then a colon.
_SPEAKER_RE = re.compile(
    r"(?:^|\n)\s*([A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){0,4})"
    r"(?:\s*[-–]{1,2}\s*([A-Za-z][A-Za-z\s,\./&]{1,70}))?"
    r"\s*:\s",
    re.MULTILINE,
)

_ROLE_KEYWORDS = (
    ("CEO", ("chief executive", "ceo")),
    ("CFO", ("chief financial", "cfo")),
    ("COO", ("chief operating", "coo")),
    ("President", ("president",)),
    ("IR", ("investor relations", "head of ir")),
    ("Analyst", ("analyst",)),
)


class FMPTranscriptFeeder(BaseFeeder):
    """Earnings-call transcripts from Financial Modeling Prep, segmented per speaker."""

    source_name = "fmp"
    # Primary corporate disclosure — high trust prior.
    _CREDIBILITY = 0.90

    # Cap emitted segments per transcript to avoid flooding the stream.
    _MAX_SEGMENTS = 60
    # Skip pure logistics turns shorter than this when they carry no signal.
    _MIN_SEGMENT_CHARS = 40

    def __init__(self, max_transcripts: int = 2) -> None:
        self.max_transcripts = max_transcripts
        self._api_key = os.getenv("FMP_API_KEY", "")
        if not self.is_available():
            logger.info("FMP_API_KEY not set or placeholder — transcript ingestion will be skipped.")

    def is_available(self) -> bool:
        return bool(self._api_key) and "YOUR_" not in self._api_key

    def _fetch(self, request: IngestionRequest) -> List[IngestedSignal]:
        ticker = request.ticker.upper()

        resp = requests.get(
            _FMP_TRANSCRIPTS_URL,
            params={"symbol": ticker, "apikey": self._api_key},
            timeout=15,
        )
        if resp.status_code in {401, 402, 403}:
            logger.warning(
                "FMP returned %d for %s — plan likely excludes transcripts; degrading to [].",
                resp.status_code, ticker,
            )
            return []
        resp.raise_for_status()
        data = resp.json()

        signals: List[IngestedSignal] = []
        for entry in (data if isinstance(data, list) else [])[: self.max_transcripts]:
            text = (entry.get("content") or entry.get("transcript") or "").strip()
            if not text:
                continue

            dt = self._parse_date(entry.get("date"))
            year = entry.get("year") or dt.year
            quarter = entry.get("quarter") or entry.get("period") or "NA"
            # Provenance pointer without leaking the API key.
            canonical = (
                f"https://financialmodelingprep.com/financial-summary/{ticker}"
                f"?source=earning-call-transcript&year={year}&quarter={quarter}"
            )

            segments = self._segment(text)
            for idx, (speaker, role, seg_text) in enumerate(segments[: self._MAX_SEGMENTS]):
                if len(seg_text) < self._MIN_SEGMENT_CHARS and (role in (None, "Operator")):
                    continue

                # Executive turns carry the strongest deception/forecast signal.
                salience = {
                    "CEO": 0.95, "CFO": 0.95, "COO": 0.9, "President": 0.9,
                    "IR": 0.55, "Analyst": 0.6, "Operator": 0.2,
                }.get(role, 0.75)

                signals.append(IngestedSignal(
                    source_id=f"fmp_{ticker}_{year}_{quarter}_{idx}",
                    source_name=self.source_name,
                    content_type=ContentType.CORPORATE_TRANSCRIPT,
                    tickers=[ticker],
                    published_at=dt,
                    canonical_url=canonical,
                    title=f"{ticker} {year} {quarter} Earnings Call — {speaker or 'Segment'}",
                    body=seg_text[:6000],
                    speaker_name=speaker,
                    speaker_role=role,
                    salience=salience,
                    source_credibility=self._CREDIBILITY,
                    raw_engagement={
                        "segment_index": float(idx),
                        "segment_chars": float(len(seg_text)),
                    },
                    is_ticker_resolved=True,  # transcript is symbol-scoped at the API
                    is_english=looks_english(seg_text),
                    is_substantive=is_substantive(seg_text),
                    author_is_low_trust=False,
                    contains_financial_keywords=contains_financial_keywords(seg_text),
                ))

        return signals

    # ----------------------------------------------------------------- helpers

    def _segment(self, text: str) -> List[Tuple[Optional[str], Optional[str], str]]:
        """Split a transcript into (speaker, role, text) turns.

        Falls back to a single unattributed segment when no speaker labels are
        detected, so the downstream node always receives usable text.
        """
        matches = list(_SPEAKER_RE.finditer(text))
        if not matches:
            return [(None, None, text.strip())]

        segments: List[Tuple[Optional[str], Optional[str], str]] = []
        for i, m in enumerate(matches):
            speaker = m.group(1).strip()
            inline_role = (m.group(2) or "").strip()
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            seg_text = text[start:end].strip()
            if not seg_text:
                continue
            role = self._infer_role(speaker, seg_text, inline_role)
            segments.append((speaker, role, seg_text))
        return segments

    @staticmethod
    def _infer_role(speaker: str, seg_text: str, inline_role: str = "") -> Optional[str]:
        """Best-effort role tag. Prefers an inline "- Role" label captured by
        _SPEAKER_RE (FMP's most common format); falls back to scanning the
        speaker label and the turn's opening for self-identified titles."""
        if speaker.lower().strip() == "operator":
            return "Operator"
        haystack = f"{inline_role} {speaker} {seg_text[:200]}".lower()
        for role, needles in _ROLE_KEYWORDS:
            if any(n in haystack for n in needles):
                return role
        return None

    @staticmethod
    def _parse_date(raw) -> datetime:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(str(raw), fmt).replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                continue
        return datetime.now(timezone.utc)