"""IndianAPI HTTP transport.

Implements the client rules in section 8.1 of the India ingestion plan:

* the key comes from settings, never from a dotenv read inside the provider;
* the kill switch and a missing key both disable the client explicitly, so a
  disabled run fails loudly instead of silently returning nothing;
* every call is budget-checked before the request and accounted after it;
* connection failures, 408 and 5xx are retried with bounded jitter, while 401,
  403, 422 and 429 are not — for IndianAPI a 429 means spent credits or a plan
  ceiling, so retrying only burns wall-clock;
* raw payloads are persisted before parsing, keyed by a request hash that never
  contains the key;
* secrets are redacted from every log line, hash input and stored artifact.

Parsing lives in ``parsers/``. This module only moves bytes and accounts for
them, which keeps it testable against a stub transport with no network.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from investment_research.platform.settings.india_provider import IndiaDataSettings, load_india_data_settings
from investment_research.platform.settings.storage import StorageSettings, load_storage_settings
from investment_research.contracts.coverage import (
    AuthenticationError,
    BudgetExhaustedError,
    CircuitOpenError,
    ProviderDisabledError,
    ProviderError,
    RateLimitedError,
)
from investment_research.data.store.base import utc_now
from investment_research.data.store.repositories.lineage import RawPayloadRepository


log = logging.getLogger(__name__)

PROVIDER_NAME = "indianapi"

#: Retried with backoff. Everything else is terminal for the call.
RETRYABLE_STATUS_CODES = frozenset({408, 500, 502, 503, 504})
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_SECONDS = 0.5
DEFAULT_BACKOFF_CAP_SECONDS = 8.0
DEFAULT_CIRCUIT_FAILURE_THRESHOLD = 3
DEFAULT_CIRCUIT_COOLDOWN_SECONDS = 60.0

#: Header names that must never reach a log, hash, or stored fixture.
_SECRET_HEADERS = frozenset({"x-api-key", "authorization", "apikey", "api-key"})

#: Quota headers seen across proxies; recorded when present for budget
#: reconciliation without depending on any single one existing.
_QUOTA_HEADERS = (
    "x-ratelimit-remaining",
    "x-ratelimit-limit",
    "x-ratelimit-reset",
    "ratelimit-remaining",
    "ratelimit-limit",
)


def redact_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Return headers with secret values replaced by a fixed marker."""

    if not headers:
        return {}
    return {
        key: ("***REDACTED***" if key.strip().lower() in _SECRET_HEADERS else value)
        for key, value in headers.items()
    }


def request_hash(endpoint: str, params: Mapping[str, Any] | None, body: Any = None) -> str:
    """Stable identity for a request, excluding credentials.

    Only the endpoint, sorted params and body participate, so the same logical
    request hashes identically across keys and plan tiers — which is what makes
    the raw-payload cache reusable and the fixtures shareable.
    """

    payload = {
        "endpoint": endpoint.strip("/"),
        "params": {str(k): params[k] for k in sorted(params)} if params else {},
        "body": body,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass
class RequestBudget:
    """In-process request accounting for one calendar day.

    A local counter is authoritative for refusing calls. ``/usage`` reconciles it
    at run boundaries, because the provider's own count is the one that bills.
    """

    daily_limit: int = 0
    day: date = field(default_factory=lambda: utc_now().date())
    used: int = 0

    def _roll(self, today: date) -> None:
        if today != self.day:
            self.day = today
            self.used = 0

    @property
    def unlimited(self) -> bool:
        # 0 means "reconcile against /usage", not "no ceiling".
        return self.daily_limit <= 0

    def remaining(self, *, today: date | None = None) -> int | None:
        self._roll(today or utc_now().date())
        if self.unlimited:
            return None
        return max(0, self.daily_limit - self.used)

    def check(self, cost: int = 1, *, today: date | None = None) -> None:
        remaining = self.remaining(today=today)
        if remaining is not None and cost > remaining:
            raise BudgetExhaustedError(
                f"IndianAPI daily budget exhausted: used {self.used}/{self.daily_limit}"
            )

    def charge(self, cost: int = 1, *, today: date | None = None) -> None:
        self._roll(today or utc_now().date())
        self.used += cost

    def reconcile(self, *, total_requests: int | None, hard_limit: int | None) -> None:
        """Adopt the provider's own counters from ``/usage``."""

        if total_requests is not None and total_requests > self.used:
            self.used = int(total_requests)
        if hard_limit is not None and hard_limit > 0:
            self.daily_limit = int(hard_limit)


@dataclass(frozen=True)
class ApiResponse:
    """One completed call, with everything needed for lineage."""

    endpoint: str
    params: dict[str, Any]
    payload: Any
    status_code: int
    request_hash: str
    body_hash: str
    fetched_at: datetime
    latency_ms: float
    attempts: int
    quota: dict[str, str] = field(default_factory=dict)
    raw_path: Path | None = None
    raw_payload_id: str | None = None


class IndianApiClient:
    """Transport for the IndianAPI stock-market product."""

    def __init__(
        self,
        settings: IndiaDataSettings | None = None,
        *,
        storage: StorageSettings | None = None,
        transport: Callable[..., Any] | None = None,
        budget: RequestBudget | None = None,
        persist_raw: bool = True,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
        raw_payload_repository: RawPayloadRepository | None = None,
        circuit_failure_threshold: int = DEFAULT_CIRCUIT_FAILURE_THRESHOLD,
        circuit_cooldown_seconds: float = DEFAULT_CIRCUIT_COOLDOWN_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings or load_india_data_settings()
        self.storage = storage or load_storage_settings()
        self._transport = transport
        self.budget = budget or RequestBudget(daily_limit=self.settings.daily_request_budget)
        self.persist_raw = persist_raw
        self.max_attempts = max(1, int(max_attempts))
        self._sleep = sleep
        self._jitter = jitter
        self.raw_payload_repository = raw_payload_repository
        self.circuit_failure_threshold = max(1, int(circuit_failure_threshold))
        self.circuit_cooldown_seconds = max(0.1, float(circuit_cooldown_seconds))
        self._monotonic = monotonic
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        self._circuit_reason = ""

    @property
    def circuit_diagnostics(self) -> dict[str, Any]:
        remaining = max(0.0, self._circuit_open_until - self._monotonic())
        return {
            "state": "open" if remaining > 0 else "closed",
            "consecutive_failures": self._consecutive_failures,
            "failure_threshold": self.circuit_failure_threshold,
            "cooldown_remaining_seconds": round(remaining, 3),
            "reason": self._circuit_reason,
        }

    def _require_circuit_closed(self) -> None:
        remaining = self._circuit_open_until - self._monotonic()
        if remaining > 0:
            raise CircuitOpenError(
                "IndianAPI circuit is open for "
                f"{remaining:.1f}s after {self._circuit_reason or 'provider failures'}"
            )
        if self._circuit_open_until:
            self._circuit_open_until = 0.0
            self._consecutive_failures = 0
            self._circuit_reason = ""

    def _record_failure(self, reason: str, *, force_open: bool = False) -> None:
        self._consecutive_failures += 1
        self._circuit_reason = " ".join(str(reason).split())[:160]
        if force_open or self._consecutive_failures >= self.circuit_failure_threshold:
            self._circuit_open_until = self._monotonic() + self.circuit_cooldown_seconds

    def _record_success(self) -> None:
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        self._circuit_reason = ""

    # -- availability ----------------------------------------------------

    @property
    def available(self) -> bool:
        return self.settings.indian_api_available

    def _require_available(self) -> None:
        if not self.settings.indian_api_enabled:
            raise ProviderDisabledError(
                "IndianAPI is disabled; set INVESTMENT_RESEARCH_ENABLE_INDIANAPI=1 to enable it"
            )
        if not self.settings.indian_api_key:
            raise ProviderDisabledError("INDIAN_API_KEY is not configured")

    # -- transport -------------------------------------------------------

    def _resolve_transport(self) -> Callable[..., Any]:
        if self._transport is not None:
            return self._transport
        import requests  # imported lazily so unit tests need no network stack

        self._transport = requests.request
        return self._transport

    def _url(self, endpoint: str) -> str:
        return f"{self.settings.indian_api_base_url}/{endpoint.strip('/')}"

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-Key": self.settings.indian_api_key,
            "Accept": "application/json",
        }

    def _backoff_seconds(self, attempt: int) -> float:
        base = min(DEFAULT_BACKOFF_CAP_SECONDS, DEFAULT_BACKOFF_SECONDS * (2 ** (attempt - 1)))
        return base * (0.5 + self._jitter() / 2.0)

    def _raw_root(self) -> Path:
        return Path(self.storage.raw_payload_root)

    def _persist(self, endpoint: str, digest: str, payload: Any) -> Path | None:
        if not self.persist_raw:
            return None
        # Content-addressed so an unchanged response costs no extra bytes and a
        # re-parse never needs a second call.
        directory = self._raw_root() / endpoint.strip("/").replace("/", "_")
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{digest}.json"
        if not path.exists():
            path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        return path

    def request(
        self,
        endpoint: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        method: str = "GET",
        cost: int = 1,
    ) -> ApiResponse:
        """Perform one accounted, retried, persisted call."""

        self._require_available()
        self._require_circuit_closed()
        self.budget.check(cost)

        clean_params = {key: value for key, value in (params or {}).items() if value is not None}
        digest = request_hash(endpoint, clean_params, json_body)
        transport = self._resolve_transport()
        url = self._url(endpoint)
        started = time.monotonic()
        last_error: Exception | None = None

        for attempt in range(1, self.max_attempts + 1):
            try:
                response = transport(
                    method,
                    url,
                    headers=self._headers(),
                    params=clean_params or None,
                    json=json_body,
                    timeout=self.settings.timeout_seconds,
                )
            except Exception as exc:  # connection/timeout failures are retryable
                last_error = exc
                if attempt >= self.max_attempts:
                    break
                self._sleep(self._backoff_seconds(attempt))
                continue

            status_code = int(getattr(response, "status_code", 0))
            headers = getattr(response, "headers", {}) or {}

            if status_code in {401, 403}:
                self._record_failure(f"HTTP {status_code} authentication failure", force_open=True)
                raise AuthenticationError(
                    f"IndianAPI rejected the key for {endpoint} (HTTP {status_code}). "
                    "Confirm INDIAN_API_BASE_URL matches the subscribed plan."
                )
            if status_code == 429:
                self._record_failure("HTTP 429 rate limit", force_open=True)
                raise RateLimitedError(
                    f"IndianAPI rate limit or credit ceiling reached on {endpoint} (HTTP 429)"
                )
            if status_code in RETRYABLE_STATUS_CODES:
                last_error = ProviderError(f"HTTP {status_code} from {endpoint}")
                if attempt >= self.max_attempts:
                    break
                self._sleep(self._backoff_seconds(attempt))
                continue
            if status_code >= 400:
                self._record_failure(f"HTTP {status_code}")
                raise ProviderError(f"HTTP {status_code} from {endpoint}")

            try:
                payload = response.json()
            except Exception as exc:
                self._record_failure("non-JSON response")
                raise ProviderError(f"{endpoint} returned a non-JSON body") from exc

            self.budget.charge(cost)
            latency_ms = (time.monotonic() - started) * 1000.0
            encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
            body_hash = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            quota = {
                name: str(headers[name])
                for name in _QUOTA_HEADERS
                if name in headers
            }
            log.debug(
                "indianapi %s %s -> %s in %.0fms (attempt %d) headers=%s",
                method,
                endpoint,
                status_code,
                latency_ms,
                attempt,
                redact_headers(headers),
            )
            fetched_at = utc_now()
            raw_path = self._persist(endpoint, body_hash, payload)
            raw_payload_id = None
            self._record_success()
            if raw_path is not None and self.raw_payload_repository is not None:
                raw_payload_id = self.raw_payload_repository.record(
                    provider=PROVIDER_NAME,
                    endpoint=endpoint.strip("/"),
                    request_hash=digest,
                    response_hash=body_hash,
                    response_path=raw_path,
                    fetched_at=fetched_at,
                    http_status=status_code,
                    content_type=str(headers.get("content-type") or "application/json"),
                    response_headers=redact_headers(headers),
                )
            return ApiResponse(
                endpoint=endpoint.strip("/"),
                params=dict(clean_params),
                payload=payload,
                status_code=status_code,
                request_hash=digest,
                body_hash=body_hash,
                fetched_at=fetched_at,
                latency_ms=latency_ms,
                attempts=attempt,
                quota=quota,
                raw_path=raw_path,
                raw_payload_id=raw_payload_id,
            )

        self._record_failure(str(last_error or "request failed"))
        raise ProviderError(
            f"{endpoint} failed after {self.max_attempts} attempts: {last_error}"
        ) from last_error

    # -- utility endpoints ----------------------------------------------

    def ping(self) -> ApiResponse:
        return self.request("ping")

    def usage(self) -> ApiResponse:
        """Fetch and adopt the provider's own request accounting."""

        response = self.request("usage")
        payload = response.payload if isinstance(response.payload, Mapping) else {}
        self.budget.reconcile(
            total_requests=_optional_int(payload.get("total_requests")),
            hard_limit=_optional_int(payload.get("hard_limit")),
        )
        return response


def _optional_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


__all__ = [
    "ApiResponse",
    "IndianApiClient",
    "PROVIDER_NAME",
    "RETRYABLE_STATUS_CODES",
    "RequestBudget",
    "redact_headers",
    "request_hash",
]
