"""Configurable credibility and blocking policy for narrative sources."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from investment_research.platform.paths import CONFIG_ROOT


DEFAULT_DOMAIN_POLICY_PATH = CONFIG_ROOT / "news_domain_policy.json"


def _normalize_domain(value: Any) -> str:
    domain = str(value or "").strip().lower().removeprefix("www.").rstrip(".")
    if not domain or "/" in domain or ":" in domain or "." not in domain:
        raise ValueError(f"invalid policy domain: {value!r}")
    return domain


def _domains(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(sorted({_normalize_domain(value) for value in values}))


def _matches(host: str, domains: tuple[str, ...]) -> bool:
    normalized = str(host or "").lower().removeprefix("www.")
    return any(normalized == domain or normalized.endswith(f".{domain}") for domain in domains)


@dataclass(frozen=True)
class DomainPolicy:
    official: tuple[str, ...]
    high: tuple[str, ...]
    low: tuple[str, ...]
    blocked: tuple[str, ...]

    @classmethod
    def load(cls, path: str | Path | None = None) -> "DomainPolicy":
        resolved = Path(path or DEFAULT_DOMAIN_POLICY_PATH).expanduser()
        if not resolved.exists():
            return cls.default()
        try:
            payload = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid news domain policy {resolved}: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("news domain policy must be a JSON object")
        return cls(
            official=_domains(payload.get("official", ())),
            high=_domains(payload.get("high", ())),
            low=_domains(payload.get("low", ())),
            blocked=_domains(payload.get("blocked", ())),
        )

    @classmethod
    def default(cls) -> "DomainPolicy":
        return cls(
            official=("bseindia.com", "nseindia.com", "nsearchives.nseindia.com", "sec.gov"),
            high=(),
            low=(),
            blocked=(),
        )

    def is_blocked(self, domain: str) -> bool:
        return _matches(domain, self.blocked)

    def credibility(self, domain: str) -> float:
        if _matches(domain, self.official):
            return 0.90
        if _matches(domain, self.high):
            return 0.80
        if _matches(domain, self.low):
            return 0.50
        return 0.70
