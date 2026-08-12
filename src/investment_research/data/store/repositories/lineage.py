"""Raw-payload lineage repository."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Mapping

from sqlalchemy import Engine, select

from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import RawPayload


class RawPayloadRepository:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    def record(
        self,
        *,
        provider: str,
        endpoint: str,
        request_hash: str,
        response_hash: str,
        response_path: str | Path,
        fetched_at: datetime,
        http_status: int,
        content_type: str | None = "application/json",
        schema_version: str = "1",
        response_headers: Mapping[str, str] | None = None,
    ) -> str:
        with session_scope(self.engine) as session:
            row = session.scalar(
                select(RawPayload).where(
                    RawPayload.provider == provider,
                    RawPayload.endpoint == endpoint,
                    RawPayload.request_hash == request_hash,
                    RawPayload.response_hash == response_hash,
                )
            )
            if row is None:
                row = RawPayload(
                    provider=provider,
                    endpoint=endpoint,
                    request_hash=request_hash,
                    response_hash=response_hash,
                    response_path=str(response_path),
                    content_type=content_type,
                    fetched_at=fetched_at,
                    http_status=int(http_status),
                    schema_version=schema_version,
                    response_headers=dict(response_headers or {}),
                )
                session.add(row)
                session.flush()
            return row.id


__all__ = ["RawPayloadRepository"]
