from __future__ import annotations

from investment_research.orchestration.reports.terminology import (
    TERMS,
    format_metric_value,
    term_for,
    validate_registry,
)


def test_registry_covers_every_scoring_metric() -> None:
    assert validate_registry() == []
    assert all(term.review_status for term in TERMS.values())


def test_metric_formats_are_retail_readable() -> None:
    assert format_metric_value(TERMS["roe"], 0.459) == "45.9%"
    assert format_metric_value(TERMS["revenue_cagr_3y"], 0.06) == "6.0%"
    assert format_metric_value(TERMS["revenue_acceleration"], 0.06) == "+6.0 pp"
    assert (
        format_metric_value(TERMS["buyback_yield"], -0.0)
        == "No meaningful net buyback"
    )
    assert format_metric_value(TERMS["piotroski_f_score"], 5) == "5 of 9 checks"


def test_display_labels_resolve_to_the_same_registry_entry() -> None:
    assert term_for("ROE") is TERMS["roe"]
    assert term_for("Revenue CAGR (3Y)") is TERMS["revenue_cagr_3y"]
    assert term_for("Price / FCF") is TERMS["price_to_fcf"]
    assert not TERMS["altman_z"].applies_to("Financial Services")
