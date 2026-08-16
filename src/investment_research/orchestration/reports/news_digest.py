"""Recent-developments news digest built from the persisted EXA news store.

This is deliberately separate from sentiment scoring. It reads the accumulated,
deduplicated, category-tagged news store (no network calls, no API cost) over a
wider window than the sentiment lookback and surfaces the actual factual
excerpts — so the report can keep the reader informed about what has recently
happened at each company, even for items that never moved a score.

The store already tags every article with a query class (earnings, guidance,
deals, regulatory, analyst, ownership). We map those to friendly headings, pick
the most informative excerpt per article (Exa summary when present, else the top
highlight, else the lead of the body), dedupe, and cap per category.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

__all__ = [
    "DigestItem",
    "TickerNewsDigest",
    "build_news_digest",
    "CATEGORY_LABELS",
]


CATEGORY_LABELS: Dict[str, str] = {
    "core": "Earnings & results",
    "guidance_management": "Guidance & management",
    "orders_deals": "Orders, deals & partnerships",
    "regulatory_legal": "Regulatory & legal",
    "analyst_actions": "Analyst actions",
    "promoter_ownership": "Ownership & promoter activity",
    "legacy": "General company news",
}

# Order categories are presented in the report.
CATEGORY_ORDER = [
    "core",
    "guidance_management",
    "orders_deals",
    "analyst_actions",
    "regulatory_legal",
    "promoter_ownership",
    "legacy",
]


@dataclass(frozen=True)
class DigestItem:
    category: str
    category_label: str
    headline: str
    excerpt: str
    source: str
    published_at: Optional[datetime]
    url: str
    credibility: float
    is_summary: bool  # True when the excerpt is an Exa abstractive summary

    @property
    def published_date(self) -> str:
        return self.published_at.date().isoformat() if self.published_at else "—"


@dataclass(frozen=True)
class TickerNewsDigest:
    ticker: str
    items: List[DigestItem] = field(default_factory=list)
    category_counts: Dict[str, int] = field(default_factory=dict)
    article_count: int = 0
    source_count: int = 0
    window_days: int = 0
    date_range: str = ""
    status: str = "empty"  # empty | loaded | unavailable

    @property
    def has_items(self) -> bool:
        return bool(self.items)


def _first_sentences(text: str, max_chars: int = 260) -> str:
    compact = " ".join(str(text or "").split())
    if not compact:
        return ""
    if len(compact) <= max_chars:
        return compact
    window = compact[:max_chars]
    for stop in (". ", "! ", "? "):
        idx = window.rfind(stop)
        if idx >= max_chars // 2:
            return window[: idx + 1].strip()
    return window.rsplit(" ", 1)[0].rstrip() + "…"


def _best_excerpt(article: Any) -> tuple[str, bool]:
    """Return (excerpt, is_summary) preferring summary, then highlight, then body."""
    summary = ""
    summary_getter = getattr(article, "summary", "")
    summary = summary_getter if isinstance(summary_getter, str) else ""
    if summary.strip():
        return _first_sentences(summary, 320), True
    highlights = getattr(article, "highlights", ()) or ()
    for highlight in highlights:
        cleaned = " ".join(str(highlight).split())
        if len(cleaned) >= 40:
            return _first_sentences(cleaned, 320), False
    body = getattr(article, "body", "") or ""
    lead = _first_sentences(body, 320)
    return lead, False


def _resolve_store(db_path: str | Path):
    """Open the news store read-only (no schema writes, works on ro mounts)."""
    try:
        from investment_research.data.evidence.store import NewsStore
    except Exception:  # pragma: no cover - import guard
        return None
    path = Path(db_path)
    if not path.exists():
        return None
    try:
        return NewsStore.open_readonly(path)
    except Exception:
        try:
            return NewsStore(path)
        except Exception:
            return None


def build_news_digest(
    tickers: List[str],
    *,
    as_of_date: Optional[str] = None,
    db_path: Optional[str | Path] = None,
    store: Any = None,
    lookback_days: int = 45,
    per_category_limit: int = 3,
    max_items: int = 12,
    min_credibility: float = 0.0,
) -> Dict[str, TickerNewsDigest]:
    """Build a per-ticker recent-developments digest from the news store.

    Reads only; never performs network I/O. Prefers a live ``store`` handed in
    by the pipeline (same file the feeder just wrote); otherwise opens the store
    read-only by path. Returns an entry for every ticker, with
    ``status='unavailable'`` when the store cannot be opened so the report can
    explain the gap rather than silently omit the section.
    """

    if store is None:
        if db_path is None:
            try:
                from investment_research.data.evidence.store import DEFAULT_NEWS_DB_PATH

                db_path = DEFAULT_NEWS_DB_PATH
            except Exception:  # pragma: no cover - import guard
                db_path = ""
        store = _resolve_store(db_path) if db_path else None

    # Resolve the window end from the run's as-of date, falling back to now.
    end = datetime.now(timezone.utc)
    if as_of_date:
        try:
            parsed = datetime.strptime(str(as_of_date)[:10], "%Y-%m-%d")
            end = parsed.replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
        except ValueError:
            pass
    start = end - timedelta(days=max(1, int(lookback_days)))

    digests: Dict[str, TickerNewsDigest] = {}
    for raw_ticker in tickers:
        ticker = str(raw_ticker).strip().upper()
        if not ticker:
            continue
        if store is None:
            digests[ticker] = TickerNewsDigest(ticker=ticker, window_days=lookback_days, status="unavailable")
            continue
        try:
            articles = store.read_articles(ticker, start=start, end=end, known_by=end)
        except Exception:
            digests[ticker] = TickerNewsDigest(ticker=ticker, window_days=lookback_days, status="unavailable")
            continue

        if min_credibility > 0.0:
            articles = [a for a in articles if float(getattr(a, "credibility", 0.0)) >= min_credibility]

        # Group by category, newest first (read_articles already sorts desc).
        grouped: Dict[str, List[Any]] = {}
        sources: set[str] = set()
        published_dates: List[datetime] = []
        for article in articles:
            category = str(getattr(article, "first_query_class", "") or "legacy")
            grouped.setdefault(category, []).append(article)
            domain = str(getattr(article, "domain", "") or "")
            if domain:
                sources.add(domain)
            published = getattr(article, "published_at", None)
            if isinstance(published, datetime):
                published_dates.append(published)

        items: List[DigestItem] = []
        category_counts: Dict[str, int] = {}
        seen_headlines: set[str] = set()
        ordered_categories = [c for c in CATEGORY_ORDER if c in grouped]
        ordered_categories += [c for c in grouped if c not in CATEGORY_ORDER]

        for category in ordered_categories:
            bucket = grouped[category]
            category_counts[category] = len(bucket)
            taken = 0
            for article in bucket:
                if taken >= per_category_limit:
                    break
                headline = " ".join(str(getattr(article, "title", "") or "").split())
                dedup_key = headline.lower()[:120]
                if not headline or dedup_key in seen_headlines:
                    continue
                excerpt, is_summary = _best_excerpt(article)
                if not excerpt:
                    continue
                seen_headlines.add(dedup_key)
                items.append(
                    DigestItem(
                        category=category,
                        category_label=CATEGORY_LABELS.get(category, category.replace("_", " ").title()),
                        headline=headline,
                        excerpt=excerpt,
                        source=str(getattr(article, "domain", "") or "unknown"),
                        published_at=getattr(article, "published_at", None),
                        url=str(getattr(article, "canonical_url", "") or ""),
                        credibility=float(getattr(article, "credibility", 0.0) or 0.0),
                        is_summary=is_summary,
                    )
                )
                taken += 1

        # Global cap, preserving category ordering then recency.
        items = items[:max_items]

        if published_dates:
            lo = min(published_dates).date().isoformat()
            hi = max(published_dates).date().isoformat()
            date_range = lo if lo == hi else f"{lo} → {hi}"
        else:
            date_range = ""

        digests[ticker] = TickerNewsDigest(
            ticker=ticker,
            items=items,
            category_counts=category_counts,
            article_count=len(articles),
            source_count=len(sources),
            window_days=lookback_days,
            date_range=date_range,
            status="loaded" if items else "empty",
        )

    return digests
