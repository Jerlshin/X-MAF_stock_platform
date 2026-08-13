"""Shared provider result and status contracts.

Section 8.2 of the India ingestion plan fixes one status vocabulary for every
provider and every coordinator. Keeping it here rather than in a market-specific
package means the US track and the India track report coverage identically, and
``orchestration/nodes/ingestion_node.py`` can consume either without branching.

The central rule is that **a missing item is a status, not an exception**. A
provider that cannot supply one symbol must still return the rest of the
universe. Only conditions that make the whole call meaningless — an unusable key,
an exhausted budget — raise.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal

from investment_research.data.store.base import utc_now


FetchStatus = Literal["provided", "loaded", "empty", "stale", "skipped", "error"]

FETCH_STATUSES: Final[frozenset[str]] = frozenset(
    {"provided", "loaded", "empty", "stale", "skipped", "error"}
)

#: Statuses that represent a usable outcome rather than a failure. ``empty`` is
#: deliberately included: a market-closed mover list is a correct answer.
SUCCESSFUL_STATUSES: Final[frozenset[str]] = frozenset({"provided", "loaded", "empty", "stale"})


class ProviderError(RuntimeError):
    """Base class for conditions that abort a whole provider call."""


class ProviderDisabledError(ProviderError):
    """The provider is switched off or has no usable credentials."""


class BudgetExhaustedError(ProviderError):
    """The configured request budget for the period is spent.

    Raised rather than returned as an empty result so a caller can never mistake
    "we chose not to ask" for "the provider had nothing".
    """


class RateLimitedError(ProviderError):
    """The provider reported HTTP 429.

    Not retried. For IndianAPI this signals exhausted credits or a plan rate
    ceiling, so an immediate retry burns wall-clock without changing the outcome.
    """


class CircuitOpenError(ProviderError):
    """Provider calls are temporarily blocked after repeated failures."""


class AuthenticationError(ProviderError):
    """HTTP 401/403. Usually a key on the wrong plan's base URL."""


@dataclass(frozen=True)
class ItemStatus:
    """Per-item outcome, keyed by symbol or by resource name."""

    status: FetchStatus
    source: str
    reason: str = ""
    record_count: int = 0
    provider_calls: int = 0
    fetched_at: datetime = field(default_factory=utc_now)
    last_complete_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.status not in FETCH_STATUSES:
            raise ValueError(f"unknown status {self.status!r}; expected one of {sorted(FETCH_STATUSES)}")

    @property
    def ok(self) -> bool:
        return self.status in SUCCESSFUL_STATUSES

    def as_dict(self) -> dict[str, Any]:
        """Render in the shape ``ingestion_node`` already stores."""

        payload: dict[str, Any] = {
            "status": self.status,
            "source": self.source,
            "count": self.record_count,
            "provider_calls": self.provider_calls,
            "fetched_at": self.fetched_at.isoformat(),
        }
        if self.reason:
            payload["reason"] = self.reason
        if self.last_complete_at is not None:
            payload["last_complete_at"] = self.last_complete_at.isoformat()
        return payload


@dataclass(frozen=True)
class ProviderResult:
    """Records plus per-item statuses from one provider operation."""

    records: tuple[Any, ...] = ()
    statuses: dict[str, ItemStatus] = field(default_factory=dict)
    provider_calls: int = 0
    warnings: tuple[str, ...] = ()

    @property
    def record_count(self) -> int:
        return len(self.records)

    @property
    def failed_items(self) -> tuple[str, ...]:
        return tuple(sorted(key for key, item in self.statuses.items() if not item.ok))

    def status_payload(self) -> dict[str, dict[str, Any]]:
        return {key: item.as_dict() for key, item in sorted(self.statuses.items())}


__all__ = [
    "AuthenticationError",
    "BudgetExhaustedError",
    "CircuitOpenError",
    "FETCH_STATUSES",
    "FetchStatus",
    "ItemStatus",
    "ProviderDisabledError",
    "ProviderError",
    "ProviderResult",
    "RateLimitedError",
    "SUCCESSFUL_STATUSES",
]
