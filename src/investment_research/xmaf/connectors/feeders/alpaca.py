import logging
import os
from datetime import datetime, timezone
from typing import List

from investment_research.xmaf.connectors.schemas import (
    ContentType,
    IngestedSignal,
    IngestionRequest,
    contains_financial_keywords,
    is_substantive,
    looks_english,
    normalize_tickers,
    ticker_is_mentioned,
)
from .base import BaseFeeder, parse_timestamp

logger = logging.getLogger(__name__)

try:
    from alpaca.data.historical.news import NewsClient
    from alpaca.data.requests import NewsRequest
    _ALPACA_SDK_AVAILABLE = True
except ImportError:
    _ALPACA_SDK_AVAILABLE = False
    logger.warning("alpaca-py not installed — Alpaca news ingestion disabled. `pip install alpaca-py`")


class AlpacaNewsFeeder(BaseFeeder):
    """Institutional news (Benzinga / Seeking Alpha, etc.) via the alpaca-py NewsClient."""

    source_name = "alpaca"
    # Benzinga-sourced institutional wire — high source-level trust prior.
    _CREDIBILITY = 0.85

    def __init__(self, count: int = 20) -> None:
        self.count = count
        self._api_key = os.getenv("ALPACA_API_KEY_ID", "")
        self._secret_key = os.getenv("ALPACA_API_SECRET_KEY", "")
        self._client = None

        if not self.is_available():
            logger.info(
                "ALPACA_API_KEY_ID not set / SDK missing — Alpaca news ingestion will be skipped. "
                "Register for a free key at https://alpaca.markets"
            )
            return

        try:
            self._client = NewsClient(api_key=self._api_key, secret_key=self._secret_key)
            logger.info("AlpacaNewsFeeder: NewsClient initialized.")
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("Alpaca NewsClient init failed: %s", exc)
            self._client = None

    def is_available(self) -> bool:
        return (
            _ALPACA_SDK_AVAILABLE
            and bool(self._api_key)
            and "YOUR_" not in self._api_key
            and bool(self._secret_key)
        )

    def _fetch(self, request: IngestionRequest) -> List[IngestedSignal]:
        if self._client is None:
            return []

        ticker = request.ticker.upper()
        cutoff = request.window_start
        window_end = request.window_end

        news_request = NewsRequest(
            symbols=ticker,
            start=cutoff,
            end=window_end,
            limit=self.count,
            include_content=True,      # capture full article bodies, not just summaries
            exclude_contentless=False, # we decide substantiveness ourselves via flags
        )
        news_set = self._client.get_news(news_request)

        # alpaca-py returns a NewsSet; surface the underlying list defensively
        # across SDK minor versions (.data['news'] vs .news).
        items = []
        data = getattr(news_set, "data", None)
        if isinstance(data, dict):
            items = data.get("news", []) or []
        if not items:
            items = getattr(news_set, "news", None) or []

        signals: List[IngestedSignal] = []
        for item in items:
            headline = (_attr(item, "headline") or "").strip()
            if not headline:
                continue

            dt = parse_timestamp(_attr(item, "created_at") or _attr(item, "updated_at"))
            if dt < cutoff or dt > window_end:
                continue

            summary = (_attr(item, "summary") or "").strip()
            content = (_attr(item, "content") or "").strip()
            body = content if len(content) > len(summary) else summary
            url = (_attr(item, "url") or "").strip() or f"https://app.alpaca.markets/news/{_attr(item, 'id')}"

            native_symbols = _attr(item, "symbols") or [ticker]
            tickers = normalize_tickers(native_symbols)
            if ticker not in tickers:
                tickers.append(ticker)

            blob = f"{headline} {body}"
            in_headline = ticker_is_mentioned(headline, ticker)
            # News carries native symbol tags, so the ticker is always resolved.
            salience = 1.0 if in_headline else (0.7 if ticker_is_mentioned(body, ticker) else 0.55)

            signals.append(IngestedSignal(
                source_id=str(_attr(item, "id") or url),
                source_name=self.source_name,
                content_type=ContentType.NEWS_SHORT,
                tickers=tickers,
                published_at=dt,
                canonical_url=url,
                title=headline,
                body=body or summary or f"See full article: {url}",
                speaker_name=_attr(item, "author") or None,
                speaker_role=None,
                salience=salience,
                source_credibility=self._CREDIBILITY,
                raw_engagement={
                    "native_symbol_count": float(len(tickers)),
                    "headline_match": 1.0 if in_headline else 0.0,
                },
                is_ticker_resolved=True,
                is_english=looks_english(blob),
                is_substantive=is_substantive(body or summary),
                author_is_low_trust=False,  # institutional wire
                contains_financial_keywords=contains_financial_keywords(blob),
            ))

        return signals


def _attr(obj, name):
    """Read a field whether the SDK gives us an object or a plain dict."""
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)
