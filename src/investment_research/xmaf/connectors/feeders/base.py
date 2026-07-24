import logging
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import List

from investment_research.xmaf.connectors.schemas import IngestedSignal, IngestionRequest

logger = logging.getLogger(__name__)


def parse_timestamp(raw) -> datetime:
    """Normalize any timestamp representation to a UTC-aware datetime."""
    if raw is None:
        return datetime.now(timezone.utc)
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        # Heuristic: treat very large values as milliseconds.
        ts = raw / 1000.0 if raw > 1e12 else raw
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    if isinstance(raw, str):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


class BaseFeeder(ABC):
    """
    Abstract base for all data-source feeders.

    Design invariants enforced here so subclasses never need to:
    - Feeders only fetch and normalize; they never analyze data.
    - `safe_fetch` is the sole entry point for the aggregator.
    - No unhandled exception ever escapes a feeder call.
    - Every feeder emits the universal `IngestedSignal` contract.
    """

    source_name: str = "BaseFeeder"

    def _set_fetch_status(self, status: str, *, count: int = 0, reason: str = "") -> None:
        self.last_fetch_status = {
            "status": status,
            "count": int(count),
            "reason": " ".join(str(reason or "").split())[:240],
        }

    def is_available(self) -> bool:
        """Return True when this feeder's credentials and dependencies are present."""
        return True

    def unavailable_reason(self) -> str:
        """Explain why an unavailable feeder is being skipped."""
        return "missing credentials or optional dependencies"

    @abstractmethod
    def _fetch(self, request: IngestionRequest) -> List[IngestedSignal]:
        """Subclass implementation. May raise — exceptions are caught by safe_fetch."""
        ...

    def safe_fetch(self, request: IngestionRequest) -> List[IngestedSignal]:
        """
        The only method the aggregator calls.
        Returns [] without raising if the feeder is unavailable or _fetch errors.
        """
        if not self.is_available():
            reason = self.unavailable_reason()
            logger.info(
                "%s is unavailable (%s) — skipping.",
                self.source_name,
                reason,
            )
            self._set_fetch_status("unavailable", reason=reason)
            return []
        try:
            payloads = self._fetch(request)
            logger.info(
                "%s: returned %d signals for %s.", self.source_name, len(payloads), request.ticker
            )
            self._set_fetch_status("loaded" if payloads else "empty", count=len(payloads))
            return payloads
        except Exception as exc:
            logger.error(
                "%s: _fetch raised an unhandled error for %s: %s",
                self.source_name, request.ticker, exc, exc_info=True,
            )
            self._set_fetch_status("error", reason=f"{type(exc).__name__}: {exc}")
            return []
