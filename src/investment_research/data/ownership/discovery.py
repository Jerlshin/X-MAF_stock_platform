"""Domain-bounded filing discovery; search snippets never become factor values."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from investment_research.data.acquisition.web_search.exa import ExaSearchClient


OFFICIAL_FILING_DOMAINS = {
    "US": ("sec.gov",),
    "INDIA": ("nseindia.com", "nsearchives.nseindia.com", "bseindia.com"),
}


@dataclass(frozen=True)
class FilingDocument:
    title: str
    url: str
    published_at: datetime
    domain: str
    request_id: str


class ExaFilingLocator:
    """Locate official ownership filings without parsing search-provided text."""

    def __init__(self, client: ExaSearchClient | None = None, *, max_results: int = 8) -> None:
        self.client = client or ExaSearchClient()
        self.max_results = max(1, min(int(max_results), 15))

    def locate(
        self,
        *,
        ticker: str,
        market: str,
        filing_type: str,
        lookback_days: int = 180,
        now: datetime | None = None,
    ) -> list[FilingDocument]:
        normalized_market = "INDIA" if str(market).strip().upper() in {"IN", "INDIA", "NSE"} else "US"
        domains = OFFICIAL_FILING_DOMAINS[normalized_market]
        end = now or datetime.now(timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        start = end - timedelta(days=max(1, int(lookback_days)))
        symbol = ticker.upper().replace(".NS", "").replace(".BO", "")
        query = f'{symbol} "{filing_type}" ownership filing'
        results = self.client.search(
            query,
            start_published_date=start,
            end_published_date=end,
            include_domains=domains,
            num_results=self.max_results,
            category="financial report",
            max_content_chars=1_000,
        )
        # Deliberately discard text/highlights.  A dedicated official-document
        # parser must fetch and normalize the selected URL.
        return [
            FilingDocument(
                title=result.title,
                url=result.url,
                published_at=result.published_at,
                domain=result.domain,
                request_id=result.request_id,
            )
            for result in results
        ]

