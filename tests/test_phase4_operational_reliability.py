"""Phase 4 cache, observability, isolation, and recovery contracts."""

from __future__ import annotations

import inspect
import os
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
import pytest

from investment_research.api import ReportRequest
from investment_research.platform.settings.india_provider import IndiaDataSettings
from investment_research.contracts.coverage import CircuitOpenError, ProviderError
from investment_research.data.acquisition.india.indianapi_client import IndianApiClient
from investment_research.orchestration.live_runner import run_live_pipeline
from investment_research.orchestration.metrics import finalize_run_metrics
from investment_research.orchestration.reports.pdf_report import (
    _fetch_price_frames,
    render_pdf_report,
)
from investment_research.orchestration.reports.retail_view import build_retail_report_view
from tests.report_golden_fixture import completed_golden_state


def test_on_demand_entrypoints_are_cache_first_by_default() -> None:
    assert inspect.signature(run_live_pipeline).parameters["refresh_data"].default is False
    assert ReportRequest().refresh_data is False


def test_report_reuses_shared_price_frame_without_fetching_again() -> None:
    cached = pd.DataFrame(
        {"Close": [100.0, 101.0]},
        index=pd.to_datetime(["2026-08-11", "2026-08-12"]),
    )
    fetcher = Mock(side_effect=AssertionError("cached price frame was fetched twice"))

    frames, _window, notes = _fetch_price_frames(
        {
            "tickers": ["TCS.NS"],
            "horizon": "long_term",
            "as_of_date": "2026-08-12",
            "price_frames": {"TCS.NS": cached},
        },
        fetcher,
    )

    assert frames["TCS.NS"] is cached
    assert notes == []
    fetcher.assert_not_called()


def test_run_metrics_expose_cost_cache_rejections_stale_and_failures() -> None:
    state = {
        "tickers": ["AAA.NS"],
        "combined_recommendations": [object()],
        "price_frames": {"AAA.NS": pd.DataFrame({"Close": [1.0]})},
        "text_corpus_stream": {"AAA.NS": [object(), object()]},
        "sentiment_outputs": {},
        "ingestion_status": {
            "AAA.NS": {
                "source_status": {
                    "indianapi_store": {
                        "entity_gate": {
                            "discard_reasons": {"entity_mismatch": 2, "listicle": 1}
                        }
                    }
                }
            }
        },
    }
    source_status = {
        "india_ingestion": {
            "provider_calls": 0,
            "cache_hits": 4,
            "statuses": {
                "fundamentals:AAA": {"status": "stale"},
                "company_evidence:AAA": {"status": "error"},
            },
        }
    }

    metrics = finalize_run_metrics(
        state,
        total_duration_ms=12.5,
        source_status=source_status,
    )["run_metrics"]

    assert metrics["provider_calls"] == 0
    assert metrics["cache_hits"] == 4
    assert metrics["provider_cost"] == {
        "amount": 0.0,
        "currency": None,
        "status": "zero_calls",
    }
    assert metrics["rejected_evidence"] == 3
    assert metrics["stale_reads"] == 1
    assert metrics["failed_sources"] == 1
    assert metrics["price_frame_cache_hits"] == 1


def test_indianapi_circuit_opens_after_bounded_failures() -> None:
    transport = Mock(side_effect=TimeoutError("fixture timeout"))
    client = IndianApiClient(
        IndiaDataSettings(
            indian_api_enabled=True,
            indian_api_base_url="https://example.test",
            indian_api_key="fixture-key",
        ),
        transport=transport,
        persist_raw=False,
        max_attempts=1,
        circuit_failure_threshold=2,
        circuit_cooldown_seconds=60.0,
        monotonic=lambda: 100.0,
    )

    with pytest.raises(ProviderError, match="failed after 1 attempts"):
        client.request("stock")
    with pytest.raises(ProviderError, match="failed after 1 attempts"):
        client.request("stock")
    with pytest.raises(CircuitOpenError, match="circuit is open"):
        client.request("stock")

    assert transport.call_count == 2
    assert client.circuit_diagnostics["state"] == "open"


def test_unscored_ticker_does_not_abort_valid_tickers() -> None:
    state = completed_golden_state()

    assert {item.ticker for item in state["combined_recommendations"]} == {
        "CESC.NS",
        "HDFCBANK.NS",
        "TCS.NS",
    }
    unavailable = build_retail_report_view(state).to_dict()["unavailable_stocks"]
    assert [item["ticker"] for item in unavailable] == ["MISSING.NS"]
    assert "MISSING.NS" in state["report_markdown"]


def test_report_render_is_arbitrary_cwd_and_network_independent(tmp_path: Path) -> None:
    state = completed_golden_state()
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    output = tmp_path / "phase4-arbitrary-cwd.pdf"
    previous = Path.cwd()
    try:
        os.chdir(unrelated)
        with patch(
            "investment_research.data.acquisition.us.market_data.MarketDataService.fetch_price_history",
            side_effect=AssertionError("arbitrary-CWD report attempted network I/O"),
        ):
            rendered = render_pdf_report(
                state,
                output,
                price_fetcher=lambda _ticker, _start, _end: pd.DataFrame(),
            )
    finally:
        os.chdir(previous)

    assert rendered.read_bytes().startswith(b"%PDF-")
