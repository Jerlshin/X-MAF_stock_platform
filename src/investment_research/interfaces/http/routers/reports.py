"""Produce a report, and serve one that was produced.

Both routes are deliberately narrow. Creating a report validates the request,
translates it into pipeline keyword arguments, and hands off to an isolated
worker — no analysis happens here. Downloading one resolves a filename under
the runtime report root and nothing else.

Two path checks matter and are not decorative: the replay manifest must resolve
*inside* the manifest root, and the run id is reduced to safe characters before
it becomes a filename. Both stop a request from naming a file elsewhere on the
host.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from investment_research.contracts.market import normalize_market, parse_tickers
from investment_research.interfaces.http.schemas import ReportRequest
from investment_research.interfaces.http.worker import run_pipeline_isolated
from investment_research.platform.paths import RUNTIME_MANIFEST_ROOT, RUNTIME_REPORT_ROOT

router = APIRouter()

MAX_TICKERS_PER_REPORT = 25


@router.post("/api/report")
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
    if len(tickers) > MAX_TICKERS_PER_REPORT:
        raise HTTPException(
            status_code=400, detail=f"Select {MAX_TICKERS_PER_REPORT} or fewer tickers."
        )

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
        return run_pipeline_isolated(pipeline_kwargs)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/api/report/{run_id}/download")
def download_report(run_id: str) -> FileResponse:
    safe_run_id = "".join(char for char in run_id if char.isalnum() or char in "-_.")
    pdf_path = RUNTIME_REPORT_ROOT / "orchestrator" / f"{safe_run_id}.pdf"
    if pdf_path.exists():
        return FileResponse(pdf_path, filename=pdf_path.name, media_type="application/pdf")
    md_path = RUNTIME_REPORT_ROOT / "orchestrator" / f"{safe_run_id}.md"
    if md_path.exists():
        return FileResponse(md_path, filename=md_path.name, media_type="text/markdown")
    raise HTTPException(status_code=404, detail="Report not found.")
