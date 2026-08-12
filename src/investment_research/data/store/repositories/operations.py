"""Repositories for ingestion lineage tables.

``fetch_watermarks`` answers "should we fetch this again?" and ``fetch_log``
answers "what happened last time?". Keeping both behind a repository means a
coordinator never writes ORM rows directly, and the cooldown rule lives in one
place rather than in every caller.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Sequence

from sqlalchemy import Engine, select

from investment_research.data.providers.base import FetchStatus, SUCCESSFUL_STATUSES
from investment_research.data.store.base import utc_now
from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import (
    FetchLog, FetchWatermark, IngestionRun, ProviderUsage, QualityAudit,
)


#: Consecutive failures after which a resource is rested rather than retried.
#: Mirrors the news store's protection against one broken symbol draining credit.
COOLDOWN_FAILURE_THRESHOLD = 3
COOLDOWN_DURATION = timedelta(hours=6)


@dataclass(frozen=True)
class WatermarkState:
    provider: str
    endpoint: str
    scope_key: str
    last_attempt_at: datetime | None
    last_success_at: datetime | None
    last_complete_at: datetime | None
    consecutive_failures: int
    status: str
    reason: str

    def is_fresh(self, max_age: timedelta, *, now: datetime | None = None) -> bool:
        if self.last_success_at is None:
            return False
        return (now or utc_now()) - self.last_success_at < max_age

    def in_cooldown(self, *, now: datetime | None = None) -> bool:
        if self.consecutive_failures < COOLDOWN_FAILURE_THRESHOLD:
            return False
        if self.last_attempt_at is None:
            return False
        return (now or utc_now()) - self.last_attempt_at < COOLDOWN_DURATION


class OperationsRepository:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    # -- watermarks ------------------------------------------------------

    def watermark(self, provider: str, endpoint: str, scope_key: str = "*") -> WatermarkState | None:
        with session_scope(self.engine) as session:
            row = session.get(FetchWatermark, (provider, endpoint, scope_key))
            if row is None:
                return None
            return WatermarkState(
                provider=row.provider,
                endpoint=row.endpoint,
                scope_key=row.scope_key,
                last_attempt_at=row.last_attempt_at,
                last_success_at=row.last_success_at,
                last_complete_at=row.last_complete_at,
                consecutive_failures=row.consecutive_failures,
                status=row.status,
                reason=row.reason,
            )

    def record_attempt(
        self,
        provider: str,
        endpoint: str,
        *,
        scope_key: str = "*",
        status: FetchStatus,
        reason: str = "",
        last_complete_at: datetime | None = None,
        now: datetime | None = None,
    ) -> None:
        """Update the watermark for one resource.

        A successful attempt clears the failure counter; a failure increments it,
        which is what eventually trips the cooldown.
        """

        moment = now or utc_now()
        succeeded = status in SUCCESSFUL_STATUSES
        with session_scope(self.engine) as session:
            row = session.get(FetchWatermark, (provider, endpoint, scope_key))
            if row is None:
                row = FetchWatermark(provider=provider, endpoint=endpoint, scope_key=scope_key)
                session.add(row)
            row.last_attempt_at = moment
            row.status = status
            row.reason = reason
            if succeeded:
                row.last_success_at = moment
                row.consecutive_failures = 0
                if last_complete_at is not None:
                    row.last_complete_at = last_complete_at
            else:
                row.consecutive_failures = int(row.consecutive_failures or 0) + 1

    # -- fetch log -------------------------------------------------------

    def log_fetch(
        self,
        provider: str,
        endpoint: str,
        *,
        scope_key: str = "*",
        status: FetchStatus,
        duration_ms: float = 0.0,
        returned_count: int = 0,
        accepted_count: int = 0,
        provider_calls: int = 0,
        warnings: Sequence[str] = (),
        error: str = "",
        raw_payload_id: str | None = None,
    ) -> str:
        entry = FetchLog(
            provider=provider,
            endpoint=endpoint,
            scope_key=scope_key,
            status=status,
            duration_ms=float(duration_ms),
            returned_count=int(returned_count),
            accepted_count=int(accepted_count),
            provider_calls=int(provider_calls),
            warnings=list(warnings),
            error=error,
            raw_payload_id=raw_payload_id,
        )
        with session_scope(self.engine) as session:
            session.add(entry)
            session.flush()
            return entry.id

    def recent_fetches(self, provider: str, limit: int = 20) -> list[dict[str, Any]]:
        with session_scope(self.engine) as session:
            rows = session.scalars(
                select(FetchLog)
                .where(FetchLog.provider == provider)
                .order_by(FetchLog.attempted_at.desc())
                .limit(limit)
            ).all()
            return [
                {
                    "endpoint": row.endpoint,
                    "scope_key": row.scope_key,
                    "status": row.status,
                    "attempted_at": row.attempted_at.isoformat() if row.attempted_at else None,
                    "returned": row.returned_count,
                    "accepted": row.accepted_count,
                    "provider_calls": row.provider_calls,
                    "warnings": list(row.warnings or []),
                    "error": row.error,
                }
                for row in rows
            ]

    # -- provider usage --------------------------------------------------

    def record_usage(
        self,
        provider: str,
        *,
        usage_total: int | None = None,
        request_delta: int | None = None,
        endpoint: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with session_scope(self.engine) as session:
            session.add(
                ProviderUsage(
                    provider=provider,
                    endpoint=endpoint,
                    usage_total=usage_total,
                    request_delta=request_delta,
                    payload=payload or {},
                )
            )

    def latest_usage(self, provider: str) -> dict[str, Any] | None:
        with session_scope(self.engine) as session:
            row = session.scalar(
                select(ProviderUsage)
                .where(ProviderUsage.provider == provider)
                .order_by(ProviderUsage.observed_at.desc())
                .limit(1)
            )
            if row is None:
                return None
            return {
                "provider": row.provider, "observed_at": row.observed_at.isoformat(),
                "endpoint": row.endpoint, "usage_total": row.usage_total,
                "request_delta": row.request_delta, "payload": dict(row.payload or {}),
            }

    # -- ingestion runs and quality ------------------------------------

    def start_run(self, *, mode: str, requested_symbols: Sequence[str]) -> str:
        row = IngestionRun(mode=mode, requested_symbols=list(requested_symbols), status="loaded")
        with session_scope(self.engine) as session:
            session.add(row)
            session.flush()
            return row.id

    def finish_run(
        self,
        run_id: str,
        *,
        status: FetchStatus,
        provider_calls: int,
        summary: dict[str, Any],
        ended_at: datetime | None = None,
    ) -> None:
        with session_scope(self.engine) as session:
            row = session.get(IngestionRun, run_id)
            if row is None:
                raise KeyError(f"unknown ingestion run {run_id}")
            row.status = status
            row.provider_calls = int(provider_calls)
            row.summary = dict(summary)
            row.ended_at = ended_at or utc_now()

    def record_quality(
        self,
        *,
        dataset: str,
        invariant: str,
        severity: str,
        decision: str,
        symbol: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> str:
        row = QualityAudit(
            dataset=dataset, invariant=invariant, severity=severity,
            decision=decision, symbol=symbol, details=details or {},
        )
        with session_scope(self.engine) as session:
            session.add(row)
            session.flush()
            return row.id


__all__ = [
    "COOLDOWN_DURATION",
    "COOLDOWN_FAILURE_THRESHOLD",
    "OperationsRepository",
    "WatermarkState",
]
