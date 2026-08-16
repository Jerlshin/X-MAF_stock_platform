"""Validate the initial per-instance cache-only Phase 8 concurrency contract."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import tempfile
import time
from pathlib import Path
from typing import Any

from investment_research.orchestration.live_runner import run_live_pipeline


TICKERS = ["TCS.NS", "RELIANCE.NS", "CESC.NS"]
TOTAL_BUDGET_MS = 30_000.0
PDF_BUDGET_MS = 10_000.0


def _percentile_95(values: list[float]) -> float:
    if not values:
        return math.inf
    ordered = sorted(values)
    position = (len(ordered) - 1) * 0.95
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _run(slot: int, wave: int, root: Path) -> dict[str, Any]:
    result = run_live_pipeline(
        TICKERS,
        market="INDIA",
        horizon="long_term",
        as_of_date="2026-08-13",
        report_dir=root / f"wave-{wave}-slot-{slot}",
        refresh_data=False,
        allow_cache_fallback=True,
        save_report=True,
        save_manifest_snapshot=False,
        enable_label_stability=False,
        report_audience="retail",
        enable_phase8_analysis=True,
    )
    metrics = dict(result.final_state.get("run_metrics", {}) or {})
    return {
        "wave": wave,
        "slot": slot,
        "total_duration_ms": float(metrics.get("total_duration_ms") or 0.0),
        "pdf_render_ms": float(
            (metrics.get("stage_durations_ms", {}) or {}).get("pdf_render") or 0.0
        ),
        "provider_calls": int(metrics.get("provider_calls") or 0),
        "scored_tickers": int(metrics.get("scored_tickers") or 0),
        "report_size_bytes": int(metrics.get("report_size_bytes") or 0),
    }


def validate(concurrency: int = 2, waves: int = 2) -> dict[str, Any]:
    if concurrency < 2 or waves < 1:
        raise ValueError("concurrency must be at least 2 and waves at least 1")
    jobs: list[dict[str, Any]] = []
    wave_wall_ms: list[float] = []
    with tempfile.TemporaryDirectory(prefix="phase8-concurrency-") as temporary:
        root = Path(temporary)
        for wave in range(waves):
            started = time.perf_counter()
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=concurrency
            ) as executor:
                futures = [
                    executor.submit(_run, slot, wave, root)
                    for slot in range(concurrency)
                ]
                jobs.extend(future.result() for future in futures)
            wave_wall_ms.append((time.perf_counter() - started) * 1_000.0)

    totals = [item["total_duration_ms"] for item in jobs]
    pdf = [item["pdf_render_ms"] for item in jobs]
    gates = {
        "job_count": len(jobs) == concurrency * waves,
        "total_p95": _percentile_95(totals) <= TOTAL_BUDGET_MS,
        "pdf_p95": _percentile_95(pdf) <= PDF_BUDGET_MS,
        "wave_wall_p95": _percentile_95(wave_wall_ms) <= TOTAL_BUDGET_MS,
        "zero_provider_calls": all(item["provider_calls"] == 0 for item in jobs),
        "all_reports_rendered": all(
            item["scored_tickers"] == len(TICKERS)
            and item["report_size_bytes"] > 50_000
            for item in jobs
        ),
    }
    return {
        "audit_date": "2026-08-13",
        "policy": "phase8-launch-concurrency-v1",
        "mode": "cache-only release database",
        "contract": {
            "concurrent_reports_per_instance": concurrency,
            "waves": waves,
            "tickers_per_report": len(TICKERS),
            "total_p95_budget_ms": TOTAL_BUDGET_MS,
            "pdf_p95_budget_ms": PDF_BUDGET_MS,
        },
        "jobs": jobs,
        "wave_wall_ms": wave_wall_ms,
        "p95_total_duration_ms": _percentile_95(totals),
        "p95_pdf_render_ms": _percentile_95(pdf),
        "p95_wave_wall_ms": _percentile_95(wave_wall_ms),
        "gates": gates,
        "passed": all(gates.values()),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--waves", type=int, default=2)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/release-evidence/2026-08-13/phase8_launch_concurrency_2026-08-13.json"),
    )
    args = parser.parse_args()
    evidence = validate(args.concurrency, args.waves)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(evidence, indent=2, sort_keys=True))
    if not evidence["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
