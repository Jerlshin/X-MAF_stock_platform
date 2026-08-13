"""Measure warm-cache/replay Phase 4 SLOs without provider access."""

from __future__ import annotations

import argparse
import json
import math
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from investment_research.orchestration.graph import build_graph
from investment_research.orchestration.live_runner import run_live_pipeline
from investment_research.orchestration.run_manifest import (
    build_manifest,
    canonical_scoring_payload,
    content_digest,
    save_manifest,
)
from tests.report_golden_fixture import completed_golden_state


TOTAL_P95_BUDGET_MS = 30_000.0
PDF_P95_BUDGET_MS = 10_000.0
TEN_TICKER_TOTAL_P95_BUDGET_MS = 60_000.0


def _synthetic_state(ticker_count: int) -> dict[str, Any]:
    base = completed_golden_state()
    snapshot_template = base["fundamental_snapshots"][0]
    output_template = base["fundamental_outputs"][0]
    tickers = [f"PHASE4-{index:02d}.NS" for index in range(ticker_count)]
    snapshots = [
        type(snapshot_template).from_dict(
            {**snapshot_template.to_dict(), "ticker": ticker}
        )
        for ticker in tickers
    ]
    outputs = [
        replace(
            output_template,
            ticker=ticker,
            alpha_score=42.0 + (index % 7) * 4.0,
        )
        for index, ticker in enumerate(tickers)
    ]
    return build_graph().invoke(
        {
            "run_id": f"phase4-{ticker_count}-ticker",
            "as_of_date": "2026-08-12",
            "horizon": "long_term",
            "market": "INDIA",
            "tickers": tickers,
            "fundamental_snapshots": snapshots,
            "fundamental_peer_snapshots": [],
            "text_corpus_stream": {ticker: [] for ticker in tickers},
            "ownership_overlays": {},
            "sentiment_lookback_days": 7,
            "precomputed_fundamental_outputs": outputs,
            "precomputed_sentiment_outputs": {},
            "precomputed_regime_output": base["regime_output"],
            "recommendation_evidence_context": {
                "model_available": False,
                "model_status": "phase4_slo_fixture",
            },
            "replay_mode": True,
            "enable_label_stability": False,
            "enable_combiner_llm_explanations": False,
            "diagnostics": [],
            "errors": {},
        }
    )


def _p95(values: list[float]) -> float:
    return float(np.percentile(values, 95, method="linear")) if values else math.inf


def _measure(ticker_count: int, iterations: int, root: Path) -> dict[str, Any]:
    state = _synthetic_state(ticker_count)
    manifest = build_manifest(
        state,
        source_status={
            "market": "INDIA",
            "india_ingestion": {"provider_calls": 0, "cache_hits": ticker_count},
        },
    )
    manifest_path = save_manifest(
        manifest,
        root / f"phase4-{ticker_count}.manifest.json",
    )
    total: list[float] = []
    pdf: list[float] = []
    digests: list[str] = []
    provider_calls: list[int] = []
    for index in range(iterations + 1):
        result = run_live_pipeline(
            [],
            replay_manifest=manifest_path,
            report_dir=root / f"reports-{ticker_count}",
            save_report=True,
            save_manifest_snapshot=False,
            enable_label_stability=False,
        )
        if index == 0:
            continue
        metrics = result.final_state["run_metrics"]
        total.append(float(metrics["total_duration_ms"]))
        pdf.append(float(metrics["stage_durations_ms"]["pdf_render"]))
        provider_calls.append(int(metrics["provider_calls"]))
        digests.append(content_digest(canonical_scoring_payload(result.final_state)))

    total_budget = (
        TOTAL_P95_BUDGET_MS if ticker_count == 3 else TEN_TICKER_TOTAL_P95_BUDGET_MS
    )
    return {
        "ticker_count": ticker_count,
        "iterations": iterations,
        "total_duration_ms": total,
        "pdf_render_ms": pdf,
        "p95_total_duration_ms": _p95(total),
        "p95_pdf_render_ms": _p95(pdf),
        "provider_calls": provider_calls,
        "unique_scoring_digests": sorted(set(digests)),
        "gates": {
            "total_duration": _p95(total) <= total_budget,
            "pdf_render": _p95(pdf) <= PDF_P95_BUDGET_MS,
            "zero_provider_calls": all(value == 0 for value in provider_calls),
            "replay_deterministic": len(set(digests)) == 1,
        },
        "budgets_ms": {"total": total_budget, "pdf_render": PDF_P95_BUDGET_MS},
    }


def validate(iterations: int = 3) -> dict[str, Any]:
    if iterations < 2:
        raise ValueError("iterations must be at least 2")
    with tempfile.TemporaryDirectory(prefix="phase4-slo-") as temporary:
        root = Path(temporary)
        runs = [_measure(count, iterations, root) for count in (3, 10)]
    gates = {
        f"{run['ticker_count']}_ticker_{name}": passed
        for run in runs
        for name, passed in run["gates"].items()
    }
    return {
        "policy": "phase4-operational-slo-v1",
        "mode": "warm-cache immutable-manifest replay",
        "runs": runs,
        "gates": gates,
        "passed": all(gates.values()),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps(validate(args.iterations), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
