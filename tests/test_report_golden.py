from __future__ import annotations

import json
from pathlib import Path

from investment_research.orchestration.live_runner import run_live_pipeline
from investment_research.orchestration.reports.pdf_report import render_pdf_report
from investment_research.orchestration.reports.retail_view import build_retail_report_view
from investment_research.orchestration.run_manifest import (
    build_manifest,
    canonical_scoring_payload,
    content_digest,
    save_manifest,
)
from tests.report_golden_fixture import completed_golden_state


FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures"
GOLDEN_VIEW_PATH = FIXTURE_ROOT / "golden_india_long_term_view.json"
BASELINE_PATH = FIXTURE_ROOT / "phase0_baseline.json"


def _normalized_view(state: dict) -> dict:
    payload = build_retail_report_view(state).to_dict()
    payload["run_id"] = "<replay-run-id>"
    return payload


def test_retail_view_matches_golden() -> None:
    expected = json.loads(GOLDEN_VIEW_PATH.read_text(encoding="utf-8"))
    assert _normalized_view(completed_golden_state()) == expected


def test_presentation_does_not_alter_scores_or_state() -> None:
    state = completed_golden_state()
    scoring_before = canonical_scoring_payload(state)
    bundle_before = build_manifest(
        state,
        source_status={"market": "INDIA", "india_ingestion": {"provider_calls": 0}},
    ).bundle.model_dump(mode="json")

    view = build_retail_report_view(state)

    assert canonical_scoring_payload(state) == scoring_before
    bundle_after = build_manifest(
        state,
        source_status={"market": "INDIA", "india_ingestion": {"provider_calls": 0}},
    ).bundle.model_dump(mode="json")
    assert bundle_after == bundle_before
    scores = {
        str(getattr(item, "ticker")): float(getattr(item, "combined_score"))
        for item in state["combined_recommendations"]
    }
    assert {stock.ticker: stock.score for stock in view.stocks} == scores


def test_retail_and_analyst_rendering_preserve_scoring(tmp_path: Path) -> None:
    state = completed_golden_state()
    scoring_before = canonical_scoring_payload(state)

    def offline_price_fetcher(_symbol: str, _start: str, _end: str):
        raise RuntimeError("golden replay intentionally has no price provider")

    retail_path = render_pdf_report(
        state,
        tmp_path / "golden-retail.pdf",
        price_fetcher=offline_price_fetcher,
        audience="retail",
    )
    analyst_path = render_pdf_report(
        state,
        tmp_path / "golden-analyst.pdf",
        price_fetcher=offline_price_fetcher,
        audience="analyst",
    )

    assert retail_path.read_bytes().startswith(b"%PDF-")
    assert analyst_path.read_bytes().startswith(b"%PDF-")
    assert canonical_scoring_payload(state) == scoring_before


def test_manifest_replay_is_scoring_and_view_deterministic(tmp_path: Path) -> None:
    completed = completed_golden_state()
    manifest = build_manifest(
        completed,
        source_status={"market": "INDIA", "india_ingestion": {"provider_calls": 0}},
    )
    path = save_manifest(manifest, tmp_path / "sanitized.manifest.json")

    first = run_live_pipeline(
        [], replay_manifest=path, save_report=False, save_manifest_snapshot=False
    )
    second = run_live_pipeline(
        [], replay_manifest=path, save_report=False, save_manifest_snapshot=False
    )

    first_digest = content_digest(canonical_scoring_payload(first.final_state))
    second_digest = content_digest(canonical_scoring_payload(second.final_state))
    assert first_digest == second_digest == manifest.expected_scoring_digest
    assert content_digest(_normalized_view(first.final_state)) == content_digest(
        _normalized_view(second.final_state)
    )
    assert _normalized_view(first.final_state) == json.loads(
        GOLDEN_VIEW_PATH.read_text(encoding="utf-8")
    )


def test_phase0_baseline_is_machine_readable_and_complete() -> None:
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    assert baseline["baseline_commit"] == "7e6f6bd"
    assert baseline["test_suite"]["collected"] >= 645
    assert baseline["test_suite"]["focused_passed"] >= 80
    assert baseline["performance_budgets"]["warm_cache_three_ticker_p95_ms"] == 30_000
    assert baseline["performance_budgets"]["pdf_render_p95_ms"] == 10_000
    assert baseline["fixture"]["scored_tickers"] == 3
    assert baseline["fixture"]["unscored_tickers"] == 1
    assert baseline["observed"]["fixture_scoring_digest"] == content_digest(
        canonical_scoring_payload(completed_golden_state())
    )
    assert baseline["observed"]["representative_scores"] == {
        "CESC.NS": 43.0,
        "HDFCBANK.NS": 59.0,
        "TCS.NS": 69.0,
    }


def test_graph_records_non_scoring_stage_metrics() -> None:
    state = completed_golden_state()
    metrics = state["run_metrics"]
    assert metrics["version"] == "run-metrics-v1"
    assert set(metrics["stage_durations_ms"]) == {
        "fundamental",
        "ingestion",
        "regime",
        "sentiment",
        "combiner",
        "report_view",
    }
    assert all(value >= 0 for value in metrics["stage_durations_ms"].values())
    assert "run_metrics" not in canonical_scoring_payload(state)
