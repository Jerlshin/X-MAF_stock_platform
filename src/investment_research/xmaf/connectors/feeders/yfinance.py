import logging
from datetime import datetime, timezone
from typing import List

from investment_research.xmaf.connectors.schemas import (
    ContentType,
    IngestedSignal,
    IngestionRequest,
    contains_financial_keywords,
    is_substantive,
    looks_english,
    ticker_is_mentioned,
)
from .base import BaseFeeder, parse_timestamp

logger = logging.getLogger(__name__)

try:
    import yfinance as yf
    _YF_AVAILABLE = True
except ImportError:
    _YF_AVAILABLE = False
    logger.warning("yfinance not installed — Yahoo news ingestion disabled.")


class YFinanceNewsFeeder(BaseFeeder):
    """Recent news headlines for a ticker via yfinance (no credentials required)."""

    source_name = "yfinance"
    # Free aggregator feed — mid-tier trust prior.
    _CREDIBILITY = 0.60

    def __init__(self, count: int = 20) -> None:
        self.count = count

    def is_available(self) -> bool:
        return _YF_AVAILABLE

    def _fetch(self, request: IngestionRequest) -> List[IngestedSignal]:
        ticker = request.ticker.upper()
        cutoff = request.window_start
        window_end = request.window_end

        news_items = yf.Ticker(ticker).get_news(count=self.count)
        signals: List[IngestedSignal] = []

        for item in (news_items or []):
            if not isinstance(item, dict):
                continue

            # yfinance now nests fields under "content"; fall back to flat dict.
            content = item.get("content", item) or item
            dt = parse_timestamp(content.get("pubDate") or content.get("providerPublishTime"))
            if dt < cutoff or dt > window_end:
                continue

            title = (content.get("title") or "").strip()
            if not title:
                continue

            provider = content.get("provider", {})
            source_label = (
                provider.get("displayName") if isinstance(provider, dict)
                else (provider if isinstance(provider, str) else "YahooFinance")
            )

            ctu = content.get("clickThroughUrl") or {}
            url = (ctu.get("url") if isinstance(ctu, dict) else None) or content.get("link") or ""
            if not url:
                url = f"https://finance.yahoo.com/quote/{ticker}"

            body = (
                content.get("body")
                or content.get("summary")
                or content.get("description")
                or ""
            ).strip()

            blob = f"{title} {body}"
            in_headline = ticker_is_mentioned(title, ticker)
            in_body = ticker_is_mentioned(body, ticker)
            salience = 1.0 if in_headline else (0.7 if in_body else 0.5)

            source_id = str(content.get("id") or item.get("uuid") or url)

            signals.append(IngestedSignal(
                source_id=source_id,
                source_name=self.source_name,
                content_type=ContentType.NEWS_SHORT,
                tickers=[ticker],
                published_at=dt,
                canonical_url=url,
                title=title,
                body=body or f"See full article: {url}",
                speaker_name=str(source_label) if source_label else None,
                speaker_role=None,
                salience=salience,
                source_credibility=self._CREDIBILITY,
                raw_engagement={"headline_match": 1.0 if in_headline else 0.0},
                # Resolved when the ticker/alias actually appears, else fall back to
                # the queried symbol (Yahoo's feed is symbol-scoped at the API level).
                is_ticker_resolved=in_headline or in_body or True,
                is_english=looks_english(blob),
                is_substantive=is_substantive(body),
                author_is_low_trust=False,
                contains_financial_keywords=contains_financial_keywords(blob),
            ))

        return signals
