"""Phase 1 presentation truthfulness and source-hygiene gates."""

from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from investment_research.orchestration.reports.pdf_report import render_pdf_report
from investment_research.orchestration.reports.retail_view import build_retail_report_view
from investment_research.orchestration.run_manifest import canonical_scoring_payload
from tests.test_pdf_report import _price_fetcher, _state


def _metric_state(metric: str, value: float, peer: float, impact: str = "positive") -> dict:
    state = _state()
    output = state["fundamental_outputs"][0]
    output.evidence = [
        {
            "metric": metric,
            "value": value,
            "peer_median": peer,
            "impact": impact,
            "note": "Sanitized Phase 1 fixture.",
        }
    ]
    output.key_metrics = {}
    return state


def test_peer_wording_exposes_values_count_and_model_direction() -> None:
    state = _metric_state("Total asset growth", 0.03, 0.13)
    metric = build_retail_report_view(state).stocks[0].metrics[0]

    assert metric.raw_value == 0.03
    assert metric.formatted_value == "3.0%"
    assert metric.peer_median_raw == 0.13
    assert metric.peer_median_formatted == "13.0%"
    assert metric.peer_count == 7
    assert metric.model_direction == "lower"
    assert "Company 3.0% vs peer median 13.0%" in metric.peer_text
    assert "ranking model rewards lower values" in metric.peer_text
    assert metric.absolute_health_status == "context_dependent"


def test_revenue_acceleration_is_labeled_in_percentage_points() -> None:
    metric = build_retail_report_view(
        _metric_state("Revenue acceleration", -0.042, 0.011, impact="negative")
    ).stocks[0].metrics[0]

    assert metric.value == "-4.2 pp"
    assert metric.unit == "percentage points"
    assert "-4.2 pp" in metric.peer_text
    assert "+1.1 pp" in metric.peer_text


@pytest.mark.parametrize(
    "value,expected_status",
    [(-0.20, "caution"), (3.50, "implausible")],
)
def test_unhealthy_or_implausible_positive_rank_is_not_a_strength(
    value: float,
    expected_status: str,
) -> None:
    stock = build_retail_report_view(
        _metric_state("Return on equity", value, -0.30)
    ).stocks[0]
    metric = stock.metrics[0]

    assert metric.absolute_health_status == expected_status
    assert any(item.kind == "caution" and "profit on" in item.title.lower() for item in stock.callouts)
    assert not any(
        item.kind == "positive" and metric.plain_name.lower() in item.body.lower()
        for item in stock.callouts
    )


def test_user_facing_score_bands_are_non_actionable_and_scores_do_not_move() -> None:
    state = _state()
    before = copy.deepcopy(canonical_scoring_payload(state))
    view = build_retail_report_view(state)
    after = canonical_scoring_payload(state)

    assert after == before
    visible_labels = " ".join(
        [stock.system_view for stock in view.stocks]
        + [stock.boundary_text for stock in view.stocks]
    ).lower()
    assert not re.search(r"\b(?:buy|sell|hold|avoid)\b", visible_labels)
    assert "fair value" in view.method_disclosure.lower()
    assert "personalised recommendation" in view.method_disclosure.lower()


def test_sources_distinguish_screened_from_used_and_links_are_http_only() -> None:
    state = _state()
    ticker = state["tickers"][0]
    state["text_corpus_stream"][ticker].extend(
        [
            {
                "source_name": "internal",
                "title": "Internal filing reference",
                "canonical_url": "urn:filing:123",
                "published_at": "2026-07-20",
            },
            {
                "source_name": "invalid",
                "title": "Non-web source",
                "canonical_url": "ftp://example.com/item",
                "published_at": "2026-07-20",
            },
        ]
    )
    stock = build_retail_report_view(state).stocks[0]

    assert stock.sources_screened >= 3
    assert stock.sources_used == 4
    assert len(stock.source_links) <= stock.sources_used
    assert all(link.url.startswith(("http://", "https://")) for link in stock.source_links)
    assert not any("urn:" in link.url or "ftp:" in link.url for link in stock.source_links)


def test_no_pdf_page_contains_only_the_disclaimer(tmp_path: Path) -> None:
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext is required for the page-content gate")
    path = render_pdf_report(
        _state(),
        tmp_path / "phase1.pdf",
        price_fetcher=_price_fetcher,
        audience="retail",
    )
    text = subprocess.run(
        ["pdftotext", "-layout", str(path), "-"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    pages = [page for page in text.split("\f") if page.strip()]
    assert pages
    for page in pages:
        content = page.replace("Research only - not investment advice", "")
        content = re.sub(r"test-run\s*\|\s*Page\s+\d+", "", content)
        assert len(re.sub(r"\s+", " ", content).strip()) >= 80


def test_pdf_click_annotations_use_only_http_schemes(tmp_path: Path) -> None:
    if not shutil.which("pdftohtml"):
        pytest.skip("pdftohtml is required for the PDF link-annotation gate")
    state = _state()
    ticker = state["tickers"][0]
    state["text_corpus_stream"][ticker].append(
        {
            "source_name": "internal",
            "title": "Internal evidence record",
            "canonical_url": "urn:filing:internal-456",
            "published_at": "2026-07-20",
        }
    )
    path = render_pdf_report(
        state,
        tmp_path / "phase1-analyst.pdf",
        price_fetcher=_price_fetcher,
        audience="analyst",
    )
    xml = subprocess.run(
        ["pdftohtml", "-xml", "-stdout", str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    uris = re.findall(r'href="([^"]+)"', xml)
    assert uris
    assert all(uri.startswith(("http://", "https://")) for uri in uris)
    assert not any("urn:" in uri for uri in uris)


def test_view_json_exposes_raw_and_formatted_metric_contract() -> None:
    view = build_retail_report_view(_metric_state("Return on equity", 0.42, 0.18))
    payload = json.loads(json.dumps(view.to_dict()))
    metric = payload["stocks"][0]["metrics"][0]
    assert metric["raw_value"] == 0.42
    assert metric["formatted_value"] == "42.0%"
    assert metric["peer_median_raw"] == 0.18
    assert metric["absolute_health_status"] == "healthy"
