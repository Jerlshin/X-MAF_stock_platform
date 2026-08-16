"""Two screener generations, both live, both served from the local store.

`/api/india/screener*` reads the daily-bar tables directly and is what the
checked-in UI calls. `/api/screener*` reads the materialized, freshness-aware
snapshot through `ScreenerRepository` and is rate-limited; it has no client in
this repository.

Neither is removed here. Retiring either is an external contract change and is
recorded as plan §20 Q3 — see docs/ARCHITECTURE_MIGRATION_STATUS.md for the
decision and its evidence. Putting them in one module at least makes the
duplication visible instead of leaving it spread across a 441-line app.

Neither generation ever calls IndianAPI: both read what ingestion already
stored.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy.exc import SQLAlchemyError

from investment_research.data.store.engine import get_engine
from investment_research.data.store.repositories import ScreenerRepository
from investment_research.data.store.repositories.market_screener import (
    HistoryPeriod,
    ScreenerSort,
    SortOrder,
    screen_stocks,
    screener_metadata,
    stock_history,
)
from investment_research.interfaces.http.deps import enforce_screener_rate_limit

router = APIRouter()

_DB_UNAVAILABLE = (
    "The India market-data database is unavailable. Run the India ingestion pipeline first."
)
_CACHE_UNAVAILABLE = "The cached India screener is unavailable."


def _valid_symbol(symbol: str, *, extra: str) -> bool:
    return bool(symbol) and len(symbol) <= 64 and all(
        char.isalnum() or char in extra for char in symbol
    )


# --------------------------------------------------------------------- gen 1: direct


@router.get("/api/india/screener/meta")
def india_screener_meta() -> dict[str, Any]:
    """Describe the locally ingested NSE daily-price database."""

    try:
        return screener_metadata(get_engine())
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail=_DB_UNAVAILABLE) from exc


@router.get("/api/india/screener")
def india_screener(
    q: str = Query(default="", max_length=80),
    sector: str = Query(default="", max_length=128),
    sort: ScreenerSort = "symbol",
    order: SortOrder = "asc",
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Return a paginated latest-price view of the ingested NSE symbols."""

    try:
        return screen_stocks(
            get_engine(),
            query=q,
            sector=sector,
            sort_by=sort,
            order=order,
            limit=limit,
            offset=offset,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail=_DB_UNAVAILABLE) from exc


@router.get("/api/india/stocks/{symbol}/history")
def india_stock_history(symbol: str, period: HistoryPeriod = "6m") -> dict[str, Any]:
    """Return stored daily OHLCV bars for an NSE symbol and chart period."""

    if not _valid_symbol(symbol, extra=".-_&"):
        raise HTTPException(status_code=400, detail="Invalid NSE symbol.")
    try:
        payload = stock_history(get_engine(), symbol, period=period)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail=_DB_UNAVAILABLE) from exc
    if payload is None:
        raise HTTPException(
            status_code=404, detail=f"No daily price history found for {symbol.upper()}."
        )
    return payload


# ------------------------------------------------------- gen 2: materialized snapshot


@router.get("/api/screener/metadata")
def cached_screener_metadata(request: Request) -> dict[str, Any]:
    """Describe the latest cached, freshness-aware screener snapshot."""

    enforce_screener_rate_limit(request)
    try:
        historical = screener_metadata(get_engine())
        latest = ScreenerRepository(get_engine()).query(page=1, page_size=1)
        return {
            **historical,
            "snapshot_at": latest["snapshot_at"],
            "snapshot_stale": latest["stale"],
            "filter_prefixes": ["min_", "max_"],
            "max_page_size": 200,
        }
    except (SQLAlchemyError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=_CACHE_UNAVAILABLE) from exc


@router.get("/api/screener")
def cached_screener(
    request: Request,
    q: str = Query(default="", max_length=80),
    sector: str = Query(default="", max_length=128),
    sort: str = Query(default="symbol", max_length=64),
    order: Literal["asc", "desc"] = "asc",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    min_price: float | None = None,
    max_price: float | None = None,
    min_change_percent: float | None = None,
    max_change_percent: float | None = None,
    min_volume: float | None = None,
    min_relative_volume: float | None = None,
    min_market_cap: float | None = None,
    max_market_cap: float | None = None,
    min_pe_ratio: float | None = None,
    max_pe_ratio: float | None = None,
    min_roe: float | None = None,
    max_debt_to_equity: float | None = None,
    max_promoter_pledged_percentage: float | None = None,
    event: str = Query(default="", max_length=96),
) -> dict[str, Any]:
    """Query the materialized screener; this endpoint never calls IndianAPI."""

    enforce_screener_rate_limit(request)
    filters = {
        key: value for key, value in {
            "q": q, "sector": sector, "min_price": min_price, "max_price": max_price,
            "min_change_percent": min_change_percent, "max_change_percent": max_change_percent,
            "min_volume": min_volume, "min_relative_volume": min_relative_volume,
            "min_market_cap": min_market_cap, "max_market_cap": max_market_cap,
            "min_pe_ratio": min_pe_ratio, "max_pe_ratio": max_pe_ratio, "min_roe": min_roe,
            "max_debt_to_equity": max_debt_to_equity,
            "max_promoter_pledged_percentage": max_promoter_pledged_percentage,
            "event": event,
        }.items() if value not in (None, "")
    }
    try:
        return ScreenerRepository(get_engine()).query(
            filters=filters, sort=sort, order=order, page=page, page_size=page_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail=_CACHE_UNAVAILABLE) from exc


@router.get("/api/screener/{symbol}")
def cached_screener_stock(symbol: str, request: Request) -> dict[str, Any]:
    enforce_screener_rate_limit(request)
    normalized = symbol.strip().upper().removesuffix(".NS")
    if not _valid_symbol(normalized, extra="-_&"):
        raise HTTPException(status_code=400, detail="Invalid NSE symbol.")
    try:
        payload = ScreenerRepository(get_engine()).query(
            filters={"q": normalized}, page=1, page_size=200
        )
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail=_CACHE_UNAVAILABLE) from exc
    item = next((row for row in payload["items"] if row["symbol"] == normalized), None)
    if item is None:
        raise HTTPException(status_code=404, detail=f"No screener snapshot found for {normalized}.")
    return item
