"""Pinned official RBI/DBIE macro-export transport."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlparse


@dataclass(frozen=True)
class RbiMacroPayload:
    content: bytes
    url: str
    content_type: str
    fetched_at: datetime


class RbiDbieProvider:
    def __init__(
        self,
        source_url: str,
        *,
        transport: Callable[..., Any] | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        parsed = urlparse(source_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (host == "rbi.org.in" or host.endswith(".rbi.org.in")):
            raise ValueError("RBI macro source must be an HTTPS URL on rbi.org.in")
        self.source_url = source_url
        self._transport = transport
        self.timeout_seconds = float(timeout_seconds)

    def _get(self) -> Callable[..., Any]:
        if self._transport is None:
            import requests

            self._transport = requests.get
        return self._transport

    def fetch(self) -> RbiMacroPayload:
        response = self._get()(
            self.source_url,
            headers={"Accept": "text/csv, application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, application/vnd.ms-excel"},
            timeout=self.timeout_seconds,
        )
        status = int(getattr(response, "status_code", 0))
        if status != 200:
            raise RuntimeError(f"RBI DBIE export returned HTTP {status}")
        content = bytes(getattr(response, "content", b"") or b"")
        if not content:
            raise ValueError("RBI DBIE export was empty")
        headers = getattr(response, "headers", {}) or {}
        return RbiMacroPayload(
            content=content,
            url=self.source_url,
            content_type=str(headers.get("content-type") or "application/octet-stream"),
            fetched_at=datetime.now(timezone.utc),
        )


__all__ = ["RbiDbieProvider", "RbiMacroPayload"]
