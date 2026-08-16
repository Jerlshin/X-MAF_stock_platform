"""FastAPI application for the StockStartAI investment research UI."""

from __future__ import annotations

import multiprocessing
import os
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from investment_research.data.store.repositories.market_screener import (
    HistoryPeriod,
    ScreenerSort,
    SortOrder,
    screen_stocks,
    screener_metadata,
    stock_history,
)
from investment_research.data.store.engine import get_engine
from investment_research.data.store.repositories import OperationsRepository, ScreenerRepository
from investment_research.data.acquisition.india.indianapi_client import PROVIDER_NAME

from investment_research.contracts.market import normalize_market, parse_tickers
from investment_research.data.reference.ticker_catalog import available_market_tickers
from investment_research.pipeline.runner import run_live_pipeline
from investment_research.orchestration.reports.retail_view import build_retail_report_view
from investment_research.platform.paths import RUNTIME_MANIFEST_ROOT, RUNTIME_REPORT_ROOT, UI_ROOT


app = FastAPI(title="StockStartAI Investment Research System")
app.mount("/ui", StaticFiles(directory=UI_ROOT), name="ui")

_SCREENER_RATE_LOCK = threading.Lock()
_SCREENER_REQUESTS: dict[str, deque[float]] = defaultdict(deque)


def _enforce_screener_rate_limit(request: Request, *, limit: int = 120, window_seconds: int = 60) -> None:
    client = request.client.host if request.client else "local"
    now = time.monotonic()
    with _SCREENER_RATE_LOCK:
        bucket = _SCREENER_REQUESTS[client]
        while bucket and now - bucket[0] >= window_seconds:
            bucket.popleft()
        if len(bucket) >= limit:
            raise HTTPException(status_code=429, detail="Screener request rate limit exceeded.")
        bucket.append(now)


class ReportRequest(BaseModel):
    tickers: list[str] = Field(default_factory=list)
    market: str = "US"
    horizon: str = "long_term"
    refresh_data: bool = False
    include_macro: bool = True
    sentiment_lookback_days: int = Field(default=7, ge=1, le=30)
    enable_llm_explanations: bool = False
    model_feature_panel: str | None = None
    as_of_date: str | None = None
    replay_manifest: str | None = None
    enable_label_stability: bool = True
    report_audience: Literal["retail", "analyst"] = "retail"
    enable_capital_returns: bool = False
    enable_valuation: bool = False
    enable_phase8_analysis: bool = False


def _model_dump(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        try:
            return value.model_dump(mode="json")
        except TypeError:
            return value.model_dump()
    if hasattr(value, "dict"):
        return value.dict()
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "__dict__"):
        return dict(value.__dict__)
    return {"value": str(value)}


def _serialize_pipeline_result(
    result: Any,
    *,
    fallback_market: str,
    fallback_horizon: str,
) -> dict[str, Any]:
    state = result.final_state
    retail_view = build_retail_report_view(state)
    report_audience = str(state.get("report_audience", "retail"))
    return {
        "run_id": result.run_id,
        "market": state.get("market", fallback_market),
        "horizon": state.get("horizon", fallback_horizon),
        "report_audience": report_audience,
        "download_url": f"/api/report/{result.run_id}/download",
        "report_path": str(result.report_path) if result.report_path else None,
        "report_pdf_path": str(result.report_pdf_path) if result.report_pdf_path else None,
        "manifest_path": str(result.manifest_path) if result.manifest_path else None,
        "report_markdown": result.report_markdown,
        "retail_view": retail_view.to_dict(),
        "source_status": result.source_status,
        "run_metrics": dict(state.get("run_metrics", {}) or {}),
        "diagnostics": state.get("diagnostics", []),
        "errors": state.get("errors", {}),
        "regime": _model_dump(state.get("regime_output")) if state.get("regime_output") else None,
        "sentiment": {
            ticker: _model_dump(output)
            for ticker, output in state.get("sentiment_outputs", {}).items()
        },
        "fundamentals": [_model_dump(item) for item in state.get("fundamental_outputs", [])],
        "recommendations": [_model_dump(item) for item in state.get("combined_recommendations", [])],
    }


def _report_worker(send_connection: Any, pipeline_kwargs: dict[str, Any]) -> None:
    """Run native model code outside the long-lived FastAPI process."""

    try:
        # Spawned workers do not necessarily inherit dotenv side effects from
        # alternate ASGI launchers, so load before any feeder is constructed.
        from investment_research.platform.environment import load_project_environment

        load_project_environment()
        result = run_live_pipeline(**pipeline_kwargs)
        payload = _serialize_pipeline_result(
            result,
            fallback_market=str(pipeline_kwargs["market"]),
            fallback_horizon=str(pipeline_kwargs["horizon"]),
        )
        send_connection.send({"ok": True, "payload": payload})
    except BaseException as exc:
        send_connection.send(
            {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        )
    finally:
        send_connection.close()


def _report_timeout_seconds() -> float:
    raw_value = os.getenv("INVESTMENT_RESEARCH_REPORT_TIMEOUT_SECONDS", "900")
    try:
        return max(30.0, float(raw_value))
    except (TypeError, ValueError):
        return 900.0


def _run_pipeline_isolated(pipeline_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Return a report payload while containing any native worker abort."""

    context = multiprocessing.get_context("spawn")
    receive_connection, send_connection = context.Pipe(duplex=False)
    process = context.Process(
        target=_report_worker,
        args=(send_connection, pipeline_kwargs),
        name="investment-report-worker",
    )
    process.start()
    send_connection.close()

    message: dict[str, Any] | None = None
    timed_out = False
    try:
        if receive_connection.poll(_report_timeout_seconds()):
            try:
                message = receive_connection.recv()
            except EOFError:
                message = None
        else:
            timed_out = True
    finally:
        receive_connection.close()

    if timed_out and process.is_alive():
        process.terminate()
    process.join(timeout=10)
    if process.is_alive():
        process.kill()
        process.join(timeout=5)
    exit_code = process.exitcode
    process.close()

    if timed_out:
        raise RuntimeError("Report worker exceeded the configured timeout.")
    if message is None:
        raise RuntimeError(f"Report worker terminated unexpectedly (exit code {exit_code}).")
    if not message.get("ok"):
        raise RuntimeError(str(message.get("error") or "Report worker failed."))
    return dict(message["payload"])


@app.get("/", response_class=FileResponse)
def index() -> FileResponse:
    return FileResponse(UI_ROOT / "index.html", media_type="text/html")


@app.get("/api/tickers")
def tickers(market: str = "US") -> dict[str, Any]:
    try:
        normalized_market = normalize_market(market)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ticker_rows = available_market_tickers(normalized_market)
    return {"market": normalized_market, "tickers": ticker_rows, "count": len(ticker_rows)}


@app.get("/api/india/screener/meta")
def india_screener_meta() -> dict[str, Any]:
    """Describe the locally ingested NSE daily-price database."""

    try:
        return screener_metadata(get_engine())
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503,
            detail="The India market-data database is unavailable. Run the India ingestion pipeline first.",
        ) from exc


@app.get("/api/india/screener")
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
        raise HTTPException(
            status_code=503,
            detail="The India market-data database is unavailable. Run the India ingestion pipeline first.",
        ) from exc


@app.get("/api/india/stocks/{symbol}/history")
def india_stock_history(symbol: str, period: HistoryPeriod = "6m") -> dict[str, Any]:
    """Return stored daily OHLCV bars for an NSE symbol and chart period."""

    if not symbol or len(symbol) > 64 or not all(char.isalnum() or char in ".-_&" for char in symbol):
        raise HTTPException(status_code=400, detail="Invalid NSE symbol.")
    try:
        payload = stock_history(get_engine(), symbol, period=period)
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503,
            detail="The India market-data database is unavailable. Run the India ingestion pipeline first.",
        ) from exc
    if payload is None:
        raise HTTPException(status_code=404, detail=f"No daily price history found for {symbol.upper()}.")
    return payload


@app.get("/api/screener/metadata")
def cached_screener_metadata(request: Request) -> dict[str, Any]:
    """Describe the latest cached, freshness-aware screener snapshot."""

    _enforce_screener_rate_limit(request)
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
        raise HTTPException(status_code=503, detail="The cached India screener is unavailable.") from exc


@app.get("/api/screener")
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

    _enforce_screener_rate_limit(request)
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
        raise HTTPException(status_code=503, detail="The cached India screener is unavailable.") from exc


@app.get("/api/screener/{symbol}")
def cached_screener_stock(symbol: str, request: Request) -> dict[str, Any]:
    _enforce_screener_rate_limit(request)
    normalized = symbol.strip().upper().removesuffix(".NS")
    if not normalized or len(normalized) > 64 or not all(char.isalnum() or char in "-_&" for char in normalized):
        raise HTTPException(status_code=400, detail="Invalid NSE symbol.")
    try:
        payload = ScreenerRepository(get_engine()).query(filters={"q": normalized}, page=1, page_size=200)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="The cached India screener is unavailable.") from exc
    item = next((row for row in payload["items"] if row["symbol"] == normalized), None)
    if item is None:
        raise HTTPException(status_code=404, detail=f"No screener snapshot found for {normalized}.")
    return item


@app.get("/api/india/ingestion/status")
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


@app.get("/api/india/ingestion/budget")
def india_ingestion_budget() -> dict[str, Any]:
    usage = OperationsRepository(get_engine()).latest_usage(PROVIDER_NAME)
    return {"provider": PROVIDER_NAME, "usage": usage, "live_provider_call": False}


@app.post("/api/report")
def create_report(request: ReportRequest) -> dict[str, Any]:
    try:
        market = normalize_market(request.market)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    replay_path: Path | None = None
    if request.replay_manifest:
        candidate = (RUNTIME_MANIFEST_ROOT / Path(request.replay_manifest).name).resolve()
        if not candidate.is_relative_to(RUNTIME_MANIFEST_ROOT.resolve()) or not candidate.exists():
            raise HTTPException(status_code=404, detail="Replay manifest not found.")
        replay_path = candidate

    tickers = parse_tickers(request.tickers, market=market)
    if not tickers and replay_path is None:
        raise HTTPException(status_code=400, detail="At least one ticker is required.")
    if len(tickers) > 25:
        raise HTTPException(status_code=400, detail="Select 25 or fewer tickers.")

    pipeline_kwargs = {
        "tickers": tickers,
        "market": market,
        "horizon": request.horizon,
        "as_of_date": request.as_of_date,
        "refresh_data": request.refresh_data,
        "allow_cache_fallback": True,
        "include_macro": request.include_macro,
        "model_feature_panel": request.model_feature_panel or None,
        "sentiment_lookback_days": request.sentiment_lookback_days,
        "enable_llm_explanations": request.enable_llm_explanations,
        "replay_manifest": str(replay_path) if replay_path is not None else None,
        "enable_label_stability": request.enable_label_stability,
        "report_audience": request.report_audience,
        "enable_capital_returns": request.enable_capital_returns,
        "enable_valuation": request.enable_valuation,
        "enable_phase8_analysis": request.enable_phase8_analysis,
    }
    try:
        return _run_pipeline_isolated(pipeline_kwargs)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/report/{run_id}/download")
def download_report(run_id: str) -> FileResponse:
    safe_run_id = "".join(char for char in run_id if char.isalnum() or char in "-_.")
    pdf_path = RUNTIME_REPORT_ROOT / "orchestrator" / f"{safe_run_id}.pdf"
    if pdf_path.exists():
        return FileResponse(pdf_path, filename=pdf_path.name, media_type="application/pdf")
    md_path = RUNTIME_REPORT_ROOT / "orchestrator" / f"{safe_run_id}.md"
    if md_path.exists():
        return FileResponse(md_path, filename=md_path.name, media_type="text/markdown")
    raise HTTPException(status_code=404, detail="Report not found.")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
