"""Validated, secret-safe settings for Indian market providers."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping


def _bool_value(value: object, *, name: str) -> bool:
    normalized = str(value).strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(f"{name} must be a boolean value")


def _integer_value(value: object, *, name: str, minimum: int) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if parsed < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return parsed


def _float_value(value: object, *, name: str, minimum: float) -> float:
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if parsed < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return parsed


@dataclass(frozen=True)
class IndiaDataSettings:
    indian_api_enabled: bool
    indian_api_base_url: str
    indian_api_key: str = field(default="", repr=False)
    batch_size: int = 50
    daily_request_budget: int = 0
    screener_refresh_seconds: int = 120
    timeout_seconds: float = 20.0
    raw_payload_ttl_days: int = 180

    @property
    def indian_api_available(self) -> bool:
        return self.indian_api_enabled and bool(self.indian_api_key)


def load_india_data_settings(environ: Mapping[str, str] | None = None) -> IndiaDataSettings:
    """Load provider settings from an existing environment mapping."""

    env = os.environ if environ is None else environ
    base_url = str(env.get("INDIAN_API_BASE_URL", "https://dev.indianapi.in")).strip().rstrip("/")
    if not base_url.startswith("https://"):
        raise ValueError("INDIAN_API_BASE_URL must be an HTTPS URL")

    return IndiaDataSettings(
        indian_api_enabled=_bool_value(
            env.get("INVESTMENT_RESEARCH_ENABLE_INDIANAPI", "0"),
            name="INVESTMENT_RESEARCH_ENABLE_INDIANAPI",
        ),
        indian_api_base_url=base_url,
        indian_api_key=str(env.get("INDIAN_API_KEY", "")).strip(),
        batch_size=_integer_value(env.get("INDIAN_API_BATCH_SIZE", "50"), name="INDIAN_API_BATCH_SIZE", minimum=1),
        daily_request_budget=_integer_value(
            env.get("INDIAN_API_DAILY_REQUEST_BUDGET", "0"),
            name="INDIAN_API_DAILY_REQUEST_BUDGET",
            minimum=0,
        ),
        screener_refresh_seconds=_integer_value(
            env.get("INDIAN_API_SCREENER_REFRESH_SECONDS", "120"),
            name="INDIAN_API_SCREENER_REFRESH_SECONDS",
            minimum=1,
        ),
        timeout_seconds=_float_value(
            env.get("INDIAN_API_TIMEOUT_SECONDS", "20"),
            name="INDIAN_API_TIMEOUT_SECONDS",
            minimum=0.1,
        ),
        raw_payload_ttl_days=_integer_value(
            env.get("INDIA_RAW_PAYLOAD_TTL_DAYS", "180"),
            name="INDIA_RAW_PAYLOAD_TTL_DAYS",
            minimum=1,
        ),
    )


__all__ = ["IndiaDataSettings", "load_india_data_settings"]
