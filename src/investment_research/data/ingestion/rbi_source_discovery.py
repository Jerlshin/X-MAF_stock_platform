"""Bounded Exa discovery for one official RBI/DBIE macro export."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from investment_research.data.acquisition.web_search.exa import ExaSearchClient


RBI_DBIE_PORTAL_URL = "https://data.rbi.org.in/DBIE/"
RBI_DOMAINS = ("data.rbi.org.in",)
RBI_QUERY = (
    f'Official RBI DBIE export from {RBI_DBIE_PORTAL_URL} '
    'Statistics Financial Sector Key Rates "Policy Repo Rate" '
    'direct CSV XLS XLSX download'
)
_EXPORT_SUFFIXES = (".csv", ".xls", ".xlsx")


def _is_direct_export_url(value: str) -> bool:
    """Reject the DBIE HTML shell and accept only export-shaped URLs."""

    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if host != "data.rbi.org.in":
        return False
    path = parsed.path.lower().rstrip("/")
    if path.endswith(_EXPORT_SUFFIXES):
        return True
    target = f"{path}?{parsed.query.lower()}"
    return path != "/dbie" and any(token in target for token in ("download", "export"))


@dataclass(frozen=True)
class RbiSourceCandidate:
    title: str
    url: str
    published_at: datetime
    request_id: str


class ExaRbiSourceLocator:
    """Return official RBI candidates; search text is never treated as factor data."""

    def __init__(self, client: ExaSearchClient | None = None, *, max_results: int = 5) -> None:
        self.client = client or ExaSearchClient()
        self.max_results = max(1, min(int(max_results), 5))

    def locate(self, *, now: datetime | None = None) -> tuple[RbiSourceCandidate, ...]:
        end = now or datetime.now(timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        results = self.client.search(
            RBI_QUERY,
            start_published_date=end - timedelta(days=20 * 366),
            end_published_date=end,
            include_domains=RBI_DOMAINS,
            num_results=self.max_results,
            max_content_chars=1_000,
            user_location="IN",
        )
        candidates = []
        for result in results:
            host = (urlparse(result.url).hostname or "").lower()
            if host == "data.rbi.org.in" and _is_direct_export_url(result.url):
                candidates.append(RbiSourceCandidate(
                    title=result.title,
                    url=result.url,
                    published_at=result.published_at,
                    request_id=result.request_id,
                ))
        return tuple(candidates)


__all__ = [
    "ExaRbiSourceLocator", "RBI_DBIE_PORTAL_URL", "RBI_DOMAINS", "RBI_QUERY",
    "RbiSourceCandidate",
]
