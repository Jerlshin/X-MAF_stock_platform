"""What a caller may ask for: the static UI shell and the ticker catalog."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from investment_research.contracts.market import normalize_market
from investment_research.data.reference.ticker_catalog import available_market_tickers
from investment_research.platform.paths import UI_ROOT

router = APIRouter()


@router.get("/", response_class=FileResponse)
def index() -> FileResponse:
    return FileResponse(UI_ROOT / "index.html", media_type="text/html")


@router.get("/api/tickers")
def tickers(market: str = "US") -> dict[str, Any]:
    try:
        normalized_market = normalize_market(market)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ticker_rows = available_market_tickers(normalized_market)
    return {"market": normalized_market, "tickers": ticker_rows, "count": len(ticker_rows)}
