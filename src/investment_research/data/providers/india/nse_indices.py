"""Official NSE daily index-close archive transport."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable

from investment_research.data.fundamental.download_india_nse_data import (
    NSE_HEADERS,
    index_close_urls,
)


@dataclass(frozen=True)
class NseIndexPayload:
    session_date: date
    content: bytes
    url: str
    fetched_at: datetime


class NseIndexHistoryProvider:
    """Download one official daily all-index CSV with bounded URL fallback."""

    def __init__(
        self,
        *,
        transport: Callable[..., Any] | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._transport = transport
        self.timeout_seconds = float(timeout_seconds)

    def _get(self) -> Callable[..., Any]:
        if self._transport is None:
            import requests

            self._transport = requests.get
        return self._transport

    def fetch_day(self, session_date: date) -> NseIndexPayload | None:
        transport = self._get()
        for url in index_close_urls(session_date):
            response = transport(url, headers=NSE_HEADERS, timeout=self.timeout_seconds)
            if int(getattr(response, "status_code", 0)) == 404:
                continue
            if int(getattr(response, "status_code", 0)) != 200:
                continue
            content = bytes(getattr(response, "content", b"") or b"")
            prefix = content[:256].lower()
            if not content or b"<html" in prefix or b"access denied" in prefix:
                continue
            return NseIndexPayload(
                session_date=session_date,
                content=content,
                url=url,
                fetched_at=datetime.now(timezone.utc),
            )
        return None


__all__ = ["NseIndexHistoryProvider", "NseIndexPayload"]
