"""Single-writer ingestion lease repository."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import Engine, or_, update
from sqlalchemy.exc import IntegrityError

from investment_research.data.store.base import ensure_utc, utc_now
from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import IngestionLease


class IngestionLeaseRepository:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    def acquire(
        self,
        name: str,
        holder_id: str,
        *,
        ttl: timedelta,
        now: datetime | None = None,
    ) -> bool:
        if ttl.total_seconds() <= 0:
            raise ValueError("lease ttl must be positive")
        observed_at = ensure_utc(now or utc_now())
        expires_at = observed_at + ttl
        with session_scope(self.engine) as session:
            result = session.execute(
                update(IngestionLease)
                .where(
                    IngestionLease.name == name,
                    or_(
                        IngestionLease.expires_at <= observed_at,
                        IngestionLease.holder_id == holder_id,
                    ),
                )
                .values(holder_id=holder_id, acquired_at=observed_at, expires_at=expires_at)
            )
            if result.rowcount:
                return True
            if session.get(IngestionLease, name) is not None:
                return False
            session.add(
                IngestionLease(
                    name=name,
                    holder_id=holder_id,
                    acquired_at=observed_at,
                    expires_at=expires_at,
                )
            )
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                return False
            return True

    def release(self, name: str, holder_id: str) -> bool:
        with session_scope(self.engine) as session:
            row = session.get(IngestionLease, name)
            if row is None or row.holder_id != holder_id:
                return False
            session.delete(row)
            return True


__all__ = ["IngestionLeaseRepository"]
