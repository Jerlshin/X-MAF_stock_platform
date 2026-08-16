"""Read-only visibility into what ingestion has fetched and what it has spent.

Reporting on the budget must never consume it: both routes read the operations
ledger and neither can trigger a provider call, which is why the budget
response states `live_provider_call: false` explicitly.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from investment_research.data.acquisition.india.indianapi_client import PROVIDER_NAME
from investment_research.data.store.engine import get_engine
from investment_research.data.store.repositories import OperationsRepository

router = APIRouter()


@router.get("/api/india/ingestion/status")
def india_ingestion_status() -> dict[str, Any]:
    operations = OperationsRepository(get_engine())
    providers = (PROVIDER_NAME, "nse_indices", "rbi_dbie", "exa")
    return {
        "provider": PROVIDER_NAME,
        "recent_fetches": operations.recent_fetches(PROVIDER_NAME, limit=25),
        "usage": operations.latest_usage(PROVIDER_NAME),
        "sources": {
            provider: operations.recent_fetches(provider, limit=25)
            for provider in providers
        },
    }


@router.get("/api/india/ingestion/budget")
def india_ingestion_budget() -> dict[str, Any]:
    usage = OperationsRepository(get_engine()).latest_usage(PROVIDER_NAME)
    return {"provider": PROVIDER_NAME, "usage": usage, "live_provider_call": False}
