"""Provider-neutral India coverage report contract."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from investment_research.data.providers.base import ItemStatus


INDIA_REQUIREMENTS = frozenset({
    "daily_bars", "fundamentals", "ownership", "company_evidence",
    "regime_indices", "regime_macro", "screener_quotes", "transcripts", "market_movers",
})


@dataclass
class IndiaCoverageReport:
    symbols: tuple[str, ...]
    as_of: datetime
    horizon: str
    requirements: tuple[str, ...]
    statuses: dict[str, ItemStatus] = field(default_factory=dict)
    provider_calls: int = 0
    cache_hits: int = 0
    quality_flags: dict[str, tuple[str, ...]] = field(default_factory=dict)
    run_id: str | None = None
    refresh_requested: bool = False
    refresh_permitted: bool = False
    skipped_reason: str = ""
    supplementary_sources: dict[str, Any] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        return bool(self.statuses) and all(item.ok and item.status != "empty" for item in self.statuses.values())

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbols": list(self.symbols), "as_of": self.as_of.isoformat(), "horizon": self.horizon,
            "requirements": list(self.requirements), "statuses": {
                key: value.as_dict() for key, value in sorted(self.statuses.items())
            },
            "provider_calls": self.provider_calls, "cache_hits": self.cache_hits,
            "quality_flags": {key: list(value) for key, value in sorted(self.quality_flags.items())},
            "run_id": self.run_id, "complete": self.complete,
            "refresh_requested": self.refresh_requested, "refresh_permitted": self.refresh_permitted,
            "skipped_reason": self.skipped_reason,
            "supplementary_sources": dict(self.supplementary_sources),
        }


def validate_requirements(requirements: set[str]) -> tuple[str, ...]:
    unknown = set(requirements) - INDIA_REQUIREMENTS
    if unknown:
        raise ValueError(f"unknown India coverage requirements: {sorted(unknown)}")
    return tuple(sorted(requirements))


__all__ = ["INDIA_REQUIREMENTS", "IndiaCoverageReport", "validate_requirements"]
