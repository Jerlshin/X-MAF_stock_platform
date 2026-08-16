"""The composition root: assemble a run, invoke the graph, write the artifacts.

Every caller — the CLI, the HTTP worker, a library user, a release validator —
arrives here. This module owns *sequence*; the modules in `assembly/` own the
work. Nothing analytical happens in this file, and nothing here is imported by
a layer below it.

There are exactly two paths and they must not converge:

**Live** gathers evidence, resolves model features under the safety gate,
builds the ownership overlay, runs the graph, writes a manifest, and renders.

**Replay** reconstructs the state from a stored manifest and runs the same
graph over it. It touches no provider, no store, and no clock-dependent input,
and it verifies that the digest it produced is the digest the manifest
recorded. Under `strict_replay` a mismatch raises rather than being reported,
because a report reproduced from a manifest that no longer scores the same way
is worse than no report.

The report Markdown is rendered twice on the live path. That is deliberate: the
graph's report node renders from the scored state, then the manifest digest and
source status are attached, and only then can the report state what evidence it
was built from.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from investment_research.analysis.fundamental.peer_universe import load_cached_market_snapshots
from investment_research.contracts.reporting import normalize_report_audience
from investment_research.data.imports.store import (
    DEFAULT_SCREENER_IMPORT_DB_PATH,
    ScreenerImportStore,
)
from investment_research.data.ingestion.coverage import IndiaCoverageReport
# Ownership *refresh* writes through a provider, so it belongs to ingestion.
# The call site below is unchanged from when the function lived here: moving it
# is structural, while forbidding a report run to write at all is the
# cache-first policy decision in plan §20 Q4, which is still open.
from investment_research.data.ingestion.ownership_refresh import refresh_india_ownership_data
from investment_research.pipeline.assembly.artifacts import (
    make_run_id,
    write_markdown_report,
    write_pdf_report,
)
from investment_research.pipeline.assembly.config import ResolvedRun, RunRequest
from investment_research.pipeline.assembly.diagnostics import compact_error
from investment_research.pipeline.assembly.inputs import (
    load_fundamental_snapshots,
    load_regime_market_data,
    prepare_india_coverage,
)
from investment_research.pipeline.assembly.model_features import resolve_model_feature_frame
from investment_research.pipeline.assembly.ownership import load_ownership_overlays
from investment_research.pipeline.graph import build_graph
from investment_research.pipeline.manifest import (
    build_manifest,
    canonical_scoring_payload,
    content_digest,
    load_manifest,
    save_manifest,
)
from investment_research.pipeline.metrics import finalize_run_metrics, record_stage_duration
from investment_research.pipeline.replay import state_from_manifest
from investment_research.platform.settings.runtime import (
    DEFAULT_DB_PATH,
    DEFAULT_OWNERSHIP_DB_PATH,
    DEFAULT_REPORT_DIR,
)
from investment_research.scoring.label_policy import LabelPolicyStore


@dataclass
class LivePipelineResult:
    """Return object for CLI and FastAPI callers."""

    run_id: str
    final_state: dict[str, Any]
    report_markdown: str
    report_path: Path | None
    report_pdf_path: Path | None = None
    manifest_path: Path | None = None
    source_status: dict[str, Any] = field(default_factory=dict)


def _render_markdown(final_state: dict[str, Any], diagnostics: list[str]) -> None:
    """Re-render the Markdown report in place, recording failure as a diagnostic."""

    try:
        from investment_research.reporting.render.markdown import render_report

        final_state["report_markdown"] = render_report(final_state)
    except Exception as exc:
        diagnostics.append(f"report:markdown_rerender=skipped ({compact_error(exc)})")


def _write_artifacts(
    final_state: dict[str, Any],
    *,
    request: RunRequest,
    run_id: str,
    diagnostics: list[str],
    report_audience: str,
    replay_mode: bool = False,
    cache_only: bool = False,
) -> tuple[dict[str, Any], Path | None, Path | None]:
    """Write the PDF, falling back to Markdown so a report file always exists.

    Returns the state rather than mutating it: `record_stage_duration` copies,
    so a caller holding the old reference would silently lose the timing.
    """

    report_markdown = final_state.get("report_markdown", "")
    if not request.save_report:
        return final_state, None, None

    pdf_started = time.perf_counter()
    report_pdf_path = write_pdf_report(
        final_state,
        report_dir=request.report_dir,
        run_id=run_id,
        diagnostics=diagnostics,
        report_audience=report_audience,
        replay_mode=replay_mode,
        cache_only=cache_only,
    )
    final_state = record_stage_duration(
        final_state, "pdf_render", (time.perf_counter() - pdf_started) * 1_000.0
    )
    report_path = report_pdf_path
    if report_path is None:
        report_path = write_markdown_report(
            report_markdown, report_dir=request.report_dir, run_id=run_id
        )
    return final_state, report_path, report_pdf_path


def _finalize(
    final_state: dict[str, Any],
    *,
    report_path: Path | None,
    report_pdf_path: Path | None,
    source_status: dict[str, Any],
    started: float,
) -> dict[str, Any]:
    """Attach artifact paths and run metrics; returns the finalized state."""

    final_state["report_path"] = str(report_path) if report_path else None
    final_state["report_pdf_path"] = str(report_pdf_path) if report_pdf_path else None
    report_size = report_path.stat().st_size if report_path and report_path.exists() else None
    final_state = finalize_run_metrics(
        final_state,
        total_duration_ms=(time.perf_counter() - started) * 1_000.0,
        source_status=source_status,
        report_size_bytes=report_size,
    )
    source_status["run_metrics"] = dict(final_state["run_metrics"])
    return final_state


def _run_replay(request: RunRequest, *, started: float, report_audience: str) -> LivePipelineResult:
    """Reproduce a run from a stored manifest, verifying its scoring digest."""

    loaded_manifest = load_manifest(request.replay_manifest)
    run_id = make_run_id(list(loaded_manifest.bundle.tickers))
    graph_started = time.perf_counter()
    replay_state = state_from_manifest(loaded_manifest, run_id=run_id)
    # The display-only flags are the one thing a replay may vary: they change
    # what the report shows, never what the manifest scored.
    replay_state["enable_capital_returns"] = bool(request.enable_capital_returns)
    replay_state["enable_valuation"] = bool(request.enable_valuation)
    replay_state["enable_phase8_analysis"] = bool(request.enable_phase8_analysis)
    final_state = build_graph().invoke(replay_state)
    final_state = record_stage_duration(
        final_state, "graph_total", (time.perf_counter() - graph_started) * 1_000.0
    )

    replay_digest = content_digest(canonical_scoring_payload(final_state))
    final_state["replay_scoring_digest"] = replay_digest
    if replay_digest != loaded_manifest.expected_scoring_digest:
        message = (
            "Replay scoring digest mismatch: "
            f"expected {loaded_manifest.expected_scoring_digest}, got {replay_digest}"
        )
        final_state.setdefault("diagnostics", []).append(f"replay:mismatch={message}")
        if request.strict_replay:
            raise RuntimeError(message)
    else:
        final_state.setdefault("diagnostics", []).append(
            f"replay:scoring_digest={replay_digest}"
        )

    manifest_path = Path(request.replay_manifest).expanduser().resolve()
    source_status = dict(loaded_manifest.bundle.source_status)
    source_status["replay_manifest"] = str(manifest_path)
    source_status["manifest_digest"] = loaded_manifest.bundle_digest
    final_state["source_status"] = source_status
    final_state["manifest_path"] = str(manifest_path)
    final_state["report_audience"] = report_audience

    diagnostics = final_state.setdefault("diagnostics", [])
    _render_markdown(final_state, diagnostics)
    report_markdown = final_state.get("report_markdown", "")

    final_state, report_path, report_pdf_path = _write_artifacts(
        final_state,
        request=request,
        run_id=run_id,
        diagnostics=diagnostics,
        report_audience=report_audience,
        replay_mode=True,
    )
    final_state = _finalize(
        final_state,
        report_path=report_path,
        report_pdf_path=report_pdf_path,
        source_status=source_status,
        started=started,
    )
    return LivePipelineResult(
        run_id=run_id,
        final_state=final_state,
        report_markdown=report_markdown,
        report_path=report_path,
        report_pdf_path=report_pdf_path,
        manifest_path=manifest_path,
        source_status=source_status,
    )


def _load_india_report_evidence(
    run: ResolvedRun,
    *,
    price_frames: dict[str, Any],
    diagnostics: list[str],
) -> tuple[dict[str, dict[str, Any]], pd.DataFrame | None]:
    """Load the six-year point-in-time frames the report and its charts need.

    They supersede the shorter model-feature slice for requested tickers and
    cost no provider I/O, which is why the report can show more history than
    the model scored on.
    """

    if not run.is_india:
        return {}, None
    try:
        from investment_research.pipeline.assembly.evidence import (
            load_india_report_evidence,
        )

        evidence = load_india_report_evidence(run.tickers, as_of_date=run.as_of_date)
        price_frames.update(evidence.price_frames)
        diagnostics.extend(evidence.diagnostics)
        return evidence.company_profiles, evidence.benchmark_price_frame
    except Exception as exc:
        diagnostics.append(f"report_evidence=unavailable:{compact_error(exc)}")
        return {}, None


def _build_evidence_feeder(run: ResolvedRun) -> tuple[dict[str, list[Any]], Any]:
    """Choose how the graph receives text evidence for this market."""

    if run.is_india:
        # Indian provider I/O belongs to the pre-graph coordinator. The graph
        # receives only normalized, PIT-filtered repository evidence.
        from investment_research.data.acquisition.feeds.aggregator import UnifiedDataFeeder
        from investment_research.data.projection.india.india_evidence import (
            IndiaStoredEvidenceFeeder,
        )

        return {}, UnifiedDataFeeder(feeders=[IndiaStoredEvidenceFeeder()])
    if not run.runtime_refresh:
        # Existing US cache formats do not yet expose a repository-only feeder;
        # an explicit empty corpus is safer than silently calling current APIs.
        return {ticker: [] for ticker in run.tickers}, None
    return {}, None


def _run_live(request: RunRequest, *, started: float, report_audience: str) -> LivePipelineResult:
    """Gather evidence, score it, and write the artifacts."""

    run = request.resolve()
    run_id = make_run_id(run.tickers)

    india_coverage: IndiaCoverageReport | None = None
    if run.is_india:
        india_coverage = prepare_india_coverage(
            run.tickers,
            as_of_date=run.as_of_date,
            horizon=request.horizon,
            refresh=run.runtime_refresh,
            include_macro=request.include_macro,
            coordinator=request.india_coordinator,
        )

    snapshots, fundamental_status, initial_errors = load_fundamental_snapshots(
        run.tickers,
        market=run.market,
        db_path=request.db_path,
        refresh_data=run.runtime_refresh,
        allow_cache_fallback=request.allow_cache_fallback,
        screener_import_db_path=request.screener_import_db_path,
        as_of_date=run.as_of_date,
    )
    if not snapshots:
        raise RuntimeError("No fundamental snapshots were available for the selected tickers.")

    regime_data = load_regime_market_data(
        market=run.market,
        as_of_date=run.as_of_date,
        include_macro=request.include_macro,
        refresh_data=run.runtime_refresh,
        allow_cache_fallback=request.allow_cache_fallback,
    )

    ownership_refresh_status: dict[str, str] = {}
    if run.is_india and run.runtime_refresh:
        ownership_refresh_status = refresh_india_ownership_data(
            run.tickers,
            as_of_date=run.as_of_date,
            db_path=request.ownership_db_path,
        )

    model_feature_started = time.perf_counter()
    model_features = resolve_model_feature_frame(
        snapshots=snapshots,
        tickers=run.tickers,
        market=run.market,
        as_of_date=run.as_of_date,
        db_path=request.db_path,
        explicit_panel=request.model_feature_panel,
        use_live_features=request.use_live_model_features,
        include_regime_features=request.include_macro,
        ownership_db_path=request.ownership_db_path,
    )
    model_feature_duration_ms = (time.perf_counter() - model_feature_started) * 1_000.0
    model_feature_frame = model_features.frame

    fundamental_peers = load_cached_market_snapshots(
        market=run.market,
        db_path=request.db_path,
        exclude_tickers=run.tickers,
        as_of_date=run.as_of_date,
    )
    ownership_overlays, ownership_status = load_ownership_overlays(
        run.tickers,
        as_of_date=run.as_of_date,
        db_path=request.ownership_db_path,
        screener_import_db_path=request.screener_import_db_path,
        market=run.market,
    )
    for ticker, refresh_status in ownership_refresh_status.items():
        loaded_status = ownership_status.get(ticker, "unavailable")
        ownership_status[ticker] = f"{refresh_status}|{loaded_status}"

    report_evidence_diagnostics: list[str] = []
    company_profiles, benchmark_price_frame = _load_india_report_evidence(
        run,
        price_frames=model_features.price_frames,
        diagnostics=report_evidence_diagnostics,
    )

    diagnostics = [
        f"data:fundamental:{ticker}={status}"
        for ticker, status in sorted(fundamental_status.items())
    ]
    diagnostics.extend(
        f"data:regime:{source}={status}"
        for source, status in sorted(regime_data.source_status.items())
    )
    diagnostics.extend(model_features.diagnostics)
    diagnostics.extend(
        f"data:ownership:{ticker}={status}" for ticker, status in sorted(ownership_status.items())
    )
    diagnostics.extend(f"data:{item}" for item in report_evidence_diagnostics)

    label_policy_store = None
    if request.enable_label_stability:
        label_policy_store = (
            LabelPolicyStore(request.label_history_db_path)
            if request.label_history_db_path is not None
            else LabelPolicyStore()
        )

    text_corpus_stream, ingestion_feeder = _build_evidence_feeder(run)

    state = {
        "run_id": run_id,
        "as_of_date": run.as_of_date,
        "horizon": request.horizon,
        "market": run.market,
        "tickers": run.tickers,
        "fundamental_snapshots": snapshots,
        "fundamental_peer_snapshots": fundamental_peers,
        "model_feature_frame": model_feature_frame,
        "sentiment_lookback_days": request.sentiment_lookback_days,
        "text_corpus_stream": text_corpus_stream,
        "ingestion_feeder": ingestion_feeder,
        "refresh_data": run.runtime_refresh,
        "ownership_overlays": ownership_overlays,
        "ownership_status": ownership_status,
        "regime_price_frame": regime_data.price_frame,
        "regime_vix_frame": regime_data.vix_frame,
        "regime_macro_frame": regime_data.macro_frame,
        "price_frames": model_features.price_frames,
        "benchmark_price_frame": benchmark_price_frame,
        "company_profiles": company_profiles,
        "enable_capital_returns": bool(request.enable_capital_returns),
        "enable_valuation": bool(request.enable_valuation),
        "enable_phase8_analysis": bool(request.enable_phase8_analysis),
        "enable_combiner_llm_explanations": request.enable_llm_explanations,
        "combiner_ollama_model": request.ollama_model or "",
        "enable_label_stability": request.enable_label_stability,
        "label_policy_store": label_policy_store,
        "material_events": dict(request.material_events or {}),
        "recommendation_evidence_context": {
            "model_available": model_feature_frame is not None,
            "model_status": model_features.status,
            "india_coverage": india_coverage.as_dict() if india_coverage is not None else {},
        },
        "diagnostics": diagnostics,
        "errors": initial_errors,
    }
    state = record_stage_duration(state, "model_features", model_feature_duration_ms)

    graph_started = time.perf_counter()
    final_state = build_graph().invoke(state)
    final_state = record_stage_duration(
        final_state, "graph_total", (time.perf_counter() - graph_started) * 1_000.0
    )
    diagnostics = final_state.setdefault("diagnostics", [])

    source_status = {
        "market": run.market,
        "fundamentals": fundamental_status,
        "sentiment": final_state.get("ingestion_status", {}),
        "ownership": ownership_status,
        "screener_import": (
            ScreenerImportStore(request.screener_import_db_path).status()
            if Path(request.screener_import_db_path).exists()
            else {"source": "authorized_operator_files", "status": "not_imported"}
        ),
        "regime": regime_data.source_status,
        "model_feature_panel": (
            str(model_features.panel_path) if model_features.panel_path is not None else None
        ),
        "model_feature_panel_status": model_features.status,
        "model_feature_source": model_features.source,
        "model_feature_safety": (
            model_features.safety.to_dict() if model_features.safety is not None else None
        ),
        "india_ingestion": india_coverage.as_dict() if india_coverage is not None else None,
    }
    final_state["source_status"] = source_status
    final_state["report_audience"] = report_audience

    # Recent-developments digest: read the accumulated EXA news store (no API cost)
    # so the report can present richer company context than sentiment scoring uses.
    # Opening the store is this layer's job — reporting only shapes what it is
    # handed. The handle the feeder just wrote to is preferred, so the digest
    # reads that file rather than opening a second connection to it.
    try:
        from investment_research.pipeline.assembly.evidence import open_news_store
        from investment_research.reporting.news_digest import build_news_digest

        final_state["news_digest"] = build_news_digest(
            run.tickers,
            as_of_date=run.as_of_date,
            store=final_state.get("news_store") or open_news_store(),
        )
    except Exception as exc:
        final_state["news_digest"] = {}
        diagnostics.append(f"report:news_digest=skipped ({compact_error(exc)})")

    saved_manifest_path: Path | None = None
    if request.save_manifest_snapshot:
        manifest_started = time.perf_counter()
        try:
            manifest = build_manifest(final_state, source_status=source_status)
            saved_manifest_path = save_manifest(manifest, request.manifest_path)
            final_state["manifest_digest"] = manifest.bundle_digest
            final_state["manifest_path"] = str(saved_manifest_path)
            source_status["manifest_path"] = str(saved_manifest_path)
            source_status["manifest_digest"] = manifest.bundle_digest
            final_state = record_stage_duration(
                final_state, "manifest", (time.perf_counter() - manifest_started) * 1_000.0
            )
        except Exception as exc:
            diagnostics.append(f"manifest:save=failed ({compact_error(exc)})")
            raise

    # Re-render only after the digest, source status, and manifest are attached.
    _render_markdown(final_state, diagnostics)
    report_markdown = final_state.get("report_markdown", "")

    final_state, report_path, report_pdf_path = _write_artifacts(
        final_state,
        request=request,
        run_id=run_id,
        diagnostics=diagnostics,
        report_audience=report_audience,
        cache_only=not run.runtime_refresh,
    )
    final_state = _finalize(
        final_state,
        report_path=report_path,
        report_pdf_path=report_pdf_path,
        source_status=source_status,
        started=started,
    )
    return LivePipelineResult(
        run_id=run_id,
        final_state=final_state,
        report_markdown=report_markdown,
        report_path=report_path,
        report_pdf_path=report_pdf_path,
        manifest_path=saved_manifest_path,
        source_status=source_status,
    )


def run_live_pipeline(
    tickers: Iterable[str] | str,
    *,
    market: str = "US",
    horizon: str = "long_term",
    as_of_date: str | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
    ownership_db_path: str | Path = DEFAULT_OWNERSHIP_DB_PATH,
    screener_import_db_path: str | Path = DEFAULT_SCREENER_IMPORT_DB_PATH,
    report_dir: str | Path = DEFAULT_REPORT_DIR,
    refresh_data: bool = False,
    allow_cache_fallback: bool = True,
    include_macro: bool = True,
    model_feature_panel: str | Path | None = None,
    use_live_model_features: bool = True,
    sentiment_lookback_days: int = 7,
    enable_llm_explanations: bool = False,
    ollama_model: str | None = None,
    save_report: bool = True,
    save_manifest_snapshot: bool = True,
    manifest_path: str | Path | None = None,
    replay_manifest: str | Path | None = None,
    strict_replay: bool = True,
    enable_label_stability: bool = True,
    label_history_db_path: str | Path | None = None,
    material_events: dict[str, str] | None = None,
    report_audience: str = "retail",
    enable_capital_returns: bool = False,
    enable_valuation: bool = False,
    enable_phase8_analysis: bool = False,
    india_coordinator: Any | None = None,
) -> LivePipelineResult:
    """Run ingestion, analysis, combination, and report generation.

    The signature is the public contract for the CLI, the HTTP worker, and
    every library caller, so it is kept verbatim; internally the arguments
    become one `RunRequest` that flows through the assembly modules.
    """

    started = time.perf_counter()
    request = RunRequest(
        tickers=tickers,
        market=market,
        horizon=horizon,
        as_of_date=as_of_date,
        db_path=db_path,
        ownership_db_path=ownership_db_path,
        screener_import_db_path=screener_import_db_path,
        report_dir=report_dir,
        refresh_data=refresh_data,
        allow_cache_fallback=allow_cache_fallback,
        include_macro=include_macro,
        model_feature_panel=model_feature_panel,
        use_live_model_features=use_live_model_features,
        sentiment_lookback_days=sentiment_lookback_days,
        enable_llm_explanations=enable_llm_explanations,
        ollama_model=ollama_model,
        save_report=save_report,
        save_manifest_snapshot=save_manifest_snapshot,
        manifest_path=manifest_path,
        replay_manifest=replay_manifest,
        strict_replay=strict_replay,
        enable_label_stability=enable_label_stability,
        label_history_db_path=label_history_db_path,
        material_events=material_events,
        report_audience=report_audience,
        enable_capital_returns=enable_capital_returns,
        enable_valuation=enable_valuation,
        enable_phase8_analysis=enable_phase8_analysis,
        india_coordinator=india_coordinator,
    )
    audience = normalize_report_audience(request.report_audience)
    if request.is_replay:
        return _run_replay(request, started=started, report_audience=audience)
    return _run_live(request, started=started, report_audience=audience)
