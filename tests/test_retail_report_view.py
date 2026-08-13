from __future__ import annotations

import copy
import json

from investment_research.orchestration.reports.quality import (
    find_internal_tokens,
    flesch_reading_ease,
)
from investment_research.orchestration.reports.retail_view import (
    build_retail_report_view,
    retail_narrative_text,
)
from investment_research.orchestration.run_manifest import canonical_scoring_payload
from tests.test_pdf_report import _state


def test_retail_view_removes_internal_vocabulary_and_preserves_state() -> None:
    state = _state()
    before = copy.deepcopy(canonical_scoring_payload(state))
    view = build_retail_report_view(state)
    after = canonical_scoring_payload(state)

    assert after == before
    assert view.stocks[0].system_view == "Highest score band"
    assert view.stocks[0].metrics[0].value == "42.0%"
    assert find_internal_tokens(retail_narrative_text(view)) == []
    assert "fundamental_base" not in json.dumps(view.to_dict())


def test_stale_and_near_boundary_risks_are_prominent() -> None:
    state = _state()
    output = state["fundamental_outputs"][0]
    output.annual_statement_age_days = 481
    output.effective_statement_age_days = None
    recommendation = state["combined_recommendations"][0]
    recommendation["near_boundary"] = True
    recommendation["boundary_distances"]["next_downgrade_points"] = 1.2

    stock = build_retail_report_view(state).stocks[0]

    titles = [item.title for item in stock.callouts]
    assert "Old financial information" in titles
    assert any("category could change" in title for title in titles)
    assert "481 days old" in stock.statement_note
    assert "fall 1.2 points" in stock.boundary_text


def test_missing_sentiment_has_explicit_no_data_copy() -> None:
    state = _state()
    state["sentiment_outputs"] = {}
    stock = build_retail_report_view(state).stocks[0]

    assert stock.sentiment_score is None
    assert stock.sentiment_label == "Not enough recent news evidence"
    assert "not enough scored recent coverage" in stock.sentiment_explanation.lower()


def test_retail_narrative_meets_readability_floor() -> None:
    view = build_retail_report_view(_state())
    assert flesch_reading_ease(retail_narrative_text(view)) >= 50
