"""
Centralized ingestion data layer — the universal evidence validation contract.

This module is the single source of truth for the shape of every record that
enters the state machine. Every source adapter under ``src/connectors/feeders/``
normalizes its native payload into :class:`IngestedSignal`, so any downstream
node (Sentiment, Technical, Fundamental, Regime) consumes one structured stream
and never reaches back into a sibling node's schema.

Design notes
------------
* Pydantic v2 only (``field_validator`` / ``ConfigDict`` / ``model_config``).
* Three property groups, per the architecture contract:
    - Group A  Numerical Weights      (salience, source_credibility, raw_engagement)
    - Group B  Contextual Anchors      (source_id, source_name, tickers, ...)
    - Group C  Filtering Flags         (is_ticker_resolved, is_english, ...)
* The flag helpers at the bottom are pure functions so adapters can compute
  Group C deterministically at fetch time without importing each other.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class ContentType(str, Enum):
    """Directs downstream parsing/LLM strategy. Kept value-compatible with the
    legacy sentiment-node contract so existing prompt routers need no remap."""

    NEWS_SHORT = "news_short"
    SOCIAL_POST = "social_post"
    CORPORATE_TRANSCRIPT = "corporate_transcript"
    DOCUMENT_OCR = "document_ocr"


# ---------------------------------------------------------------------------
# Request contract (neutral — no node owns it)
# ---------------------------------------------------------------------------


class IngestionRequest(BaseModel):
    """Universal fetch request handed to every feeder.

    Structurally identical to the legacy ``SentimentNodeInput`` (``ticker`` +
    ``lookback_days``), so callers still passing that object keep working by
    duck typing. New call sites should construct this instead.
    """

    model_config = ConfigDict(extra="ignore")

    ticker: str = Field(..., description="Target asset, e.g. 'NVDA'.")
    lookback_days: int = Field(
        default=7, ge=1, le=30, description="How far back to scan, in days."
    )
    as_of: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Immutable point-in-time boundary for this request.",
    )
    window_start: datetime | None = Field(
        default=None,
        description="Inclusive evidence-window start; derived from lookback when omitted.",
    )
    window_end: datetime | None = Field(
        default=None,
        description="Inclusive evidence-window end; defaults to as_of.",
    )

    @field_validator("ticker")
    @classmethod
    def _upper_ticker(cls, v: str) -> str:
        cleaned = v.upper().strip()
        if not cleaned:
            raise ValueError("ticker must be a non-empty symbol")
        return cleaned

    @field_validator("as_of", "window_start", "window_end")
    @classmethod
    def _utc_boundary(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def _resolve_window(self) -> "IngestionRequest":
        end = self.window_end or self.as_of
        start = self.window_start or (end - timedelta(days=self.lookback_days))
        if start > end:
            raise ValueError("window_start cannot be after window_end")
        if end > self.as_of:
            raise ValueError("window_end cannot be after as_of")
        self.window_start = start
        self.window_end = end
        return self


# ---------------------------------------------------------------------------
# The universal ingestion contract
# ---------------------------------------------------------------------------


class IngestedSignal(BaseModel):
    """The atomic, source-agnostic unit produced by every feeder."""

    model_config = ConfigDict(
        extra="forbid",       # contract is closed; unknown keys are a bug, not data
        validate_assignment=True,
        use_enum_values=True,  # serialize ContentType as its string value
    )

    # ------------------------------------------------------------------ B: anchors
    source_id: str = Field(
        ..., min_length=1, description="Unique platform-native record ID (audit key)."
    )
    source_name: str = Field(
        ..., min_length=1, description="Origin platform: 'alpaca' | 'reddit' | 'yfinance' | 'fmp'."
    )
    content_type: ContentType = Field(
        default=ContentType.NEWS_SHORT, description="Parsing strategy hint for downstream nodes."
    )
    tickers: List[str] = Field(
        default_factory=list, description="Validated, uppercased ticker symbols this signal concerns."
    )
    published_at: datetime = Field(..., description="Source-supplied publish time (coerced to UTC).")
    ingested_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Pipeline ingestion time (UTC).",
    )
    canonical_url: str = Field(
        ..., min_length=1, description="Ground-truth provenance link for XAI narratives."
    )

    title: Optional[str] = Field(default=None, description="Headline / post title / transcript label.")
    body: str = Field(default="", description="Maximum available text for this item.")

    # Optional transcript / authorship metadata
    speaker_name: Optional[str] = Field(default=None, description="Author, executive, or Reddit user.")
    speaker_role: Optional[str] = Field(default=None, description="e.g. 'CEO', 'CFO', 'Analyst', 'Operator'.")

    # ------------------------------------------------------------------ A: weights
    salience: float = Field(
        ..., ge=0.0, le=1.0, description="Normalized importance of this record (0-1)."
    )
    source_credibility: float = Field(
        default=0.5, ge=0.0, le=1.0, description="Source-level trust prior (0-1)."
    )
    raw_engagement: Dict[str, float] = Field(
        default_factory=dict,
        description="Platform-native numbers: votes, comments, shares, relevance, etc.",
    )

    # ------------------------------------------------------------------ C: flags
    is_ticker_resolved: bool = Field(
        ..., description="True if at least one ticker was concretely resolved for this record."
    )
    is_english: bool = Field(default=True, description="Heuristic English-language flag.")
    is_substantive: bool = Field(
        default=True, description="False for stubs/link-only/empty bodies (Tier-1 can drop)."
    )
    author_is_low_trust: bool = Field(
        default=False, description="True for low-karma / brand-new / unverifiable authors."
    )
    contains_financial_keywords: bool = Field(
        default=False, description="True if recognized finance vocabulary is present."
    )

    # ------------------------------------------------------------------ validators

    @field_validator("tickers", mode="before")
    @classmethod
    def _normalize_tickers(cls, v: Any) -> List[str]:
        if v is None:
            return []
        if isinstance(v, str):
            v = [v]
        out: List[str] = []
        seen = set()
        for raw in v:
            if raw is None:
                continue
            sym = str(raw).upper().strip()
            if sym and sym not in seen and _TICKER_RE.match(sym):
                seen.add(sym)
                out.append(sym)
        return out

    @field_validator("published_at", "ingested_at")
    @classmethod
    def _ensure_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v.astimezone(timezone.utc)

    @field_validator("canonical_url")
    @classmethod
    def _clean_url(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("canonical_url must be a non-empty provenance link")
        return cleaned

    @field_validator("body")
    @classmethod
    def _strip_body(cls, v: str) -> str:
        return (v or "").strip()


# ---------------------------------------------------------------------------
# Group C helpers — pure functions, computed by adapters at fetch time
# ---------------------------------------------------------------------------

# Indian exchange suffixes and longer listed symbols (for example
# ``BAJAJHLDNG.NS``) exceed the original US-centric ten-character cap.
_TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,19}$")

# Minimum body length (chars) to be considered worth a FinBERT forward pass.
SUBSTANTIVE_MIN_CHARS = 80

FINANCIAL_KEYWORDS = frozenset({
    "earnings", "beat", "miss", "guidance", "revenue", "profit", "eps",
    "acquisition", "merger", "buyback", "dividend", "lawsuit", "upgrade",
    "downgrade", "price target", "bull", "bear", "short", "squeeze", "ceo",
    "cfo", "margin", "outlook", "forecast", "valuation", "debt", "cash flow",
})

# Company-name aliases so cashtag-free mentions still resolve a ticker.
TICKER_ALIASES: Dict[str, List[str]] = {
    "NVDA": ["nvidia"], "AAPL": ["apple"], "MSFT": ["microsoft"],
    "GOOGL": ["google", "alphabet"], "META": ["meta", "facebook"],
    "TSLA": ["tesla"], "AMZN": ["amazon"], "AMD": ["amd", "advanced micro"],
    "RELIANCE": ["reliance industries", "ril"],
    "AARTIPHARM": ["aarti pharmalabs"],
    "TCS": ["tata consultancy services"],
    "HDFCBANK": ["hdfc bank"],
    "INFY": ["infosys"],
    "ICICIBANK": ["icici bank"],
    "SBIN": ["state bank of india", "sbi"],
    "BHARTIARTL": ["bharti airtel", "airtel"],
    "LT": ["larsen & toubro", "larsen and toubro"],
    "AXISBANK": ["axis bank"],
    "ITC": ["itc limited"],
}


def normalize_tickers(values: Any) -> List[str]:
    """Public helper mirroring the model validator, for adapter-side use."""
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    out: List[str] = []
    seen = set()
    for raw in values:
        if raw is None:
            continue
        sym = str(raw).upper().strip()
        if sym and sym not in seen and _TICKER_RE.match(sym):
            seen.add(sym)
            out.append(sym)
    return out


def contains_financial_keywords(text: str) -> bool:
    if not text:
        return False
    lowered = text.lower()
    return any(kw in lowered for kw in FINANCIAL_KEYWORDS)


def is_substantive(text: str, min_chars: int = SUBSTANTIVE_MIN_CHARS) -> bool:
    """Reject empty, placeholder, or link-only bodies before they cost inference."""
    if not text:
        return False
    stripped = text.strip()
    if len(stripped) < min_chars:
        return False
    low = stripped.lower()
    if low.startswith(("[link post]", "[no body", "see full article", "read full article")):
        return False
    return True


def looks_english(text: str, threshold: float = 0.85) -> bool:
    """Cheap, dependency-free English heuristic: ASCII-letter dominance.

    Not a language classifier — just a gate so non-Latin scripts are routed
    away from an English-only FinBERT. Defaults to True on thin input.
    """
    if not text:
        return True
    alpha = [c for c in text if c.isalpha()]
    if not alpha:
        return True
    ascii_alpha = sum(1 for c in alpha if ord(c) < 128)
    return (ascii_alpha / len(alpha)) >= threshold


def ticker_is_mentioned(text: str, ticker: str) -> bool:
    """True if the ticker symbol, cashtag, or a known alias appears in text."""
    if not text:
        return False
    low = text.lower()
    ticker_key = ticker.upper().strip()
    base_key = ticker_key.removesuffix(".NS").removesuffix(".BO")
    for key in dict.fromkeys((ticker_key, base_key)):
        sym = key.lower()
        if f"${sym}" in low:
            return True
        # word-boundary match for the bare symbol to avoid substring false positives
        if re.search(rf"\b{re.escape(sym)}\b", low):
            return True
        for alias in TICKER_ALIASES.get(key, []):
            if alias in low:
                return True
    return False
