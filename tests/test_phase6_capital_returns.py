from __future__ import annotations

import math

from investment_research.data.fundamental.schemas import FundamentalSnapshot
from investment_research.orchestration.reports.capital_returns import (
    INDIA_STATUTORY_TAX_FALLBACK,
    calculate_capital_returns,
)
from investment_research.orchestration.reports.retail_view import build_retail_report_view
from investment_research.orchestration.run_manifest import canonical_scoring_payload, content_digest
from tests.report_golden_fixture import completed_golden_state


PERIODS = [f"{year}-03-31" for year in range(2020, 2026)]


def _snapshot(*, sector: str = "Information Technology", include_tax: bool = True) -> FundamentalSnapshot:
    invested = [100.0, 110.0, 120.0, 130.0, 140.0, 150.0]
    derived = {
        "annual_operating_income": dict.fromkeys(PERIODS, 20.0),
        "annual_total_debt": {period: 20.0 for period in PERIODS},
        "annual_equity": {period: value + 10.0 for period, value in zip(PERIODS, invested)},
        "annual_cash": dict.fromkeys(PERIODS, 30.0),
        "annual_capex": dict.fromkeys(PERIODS, -5.0),
        "annual_acquisitions": {period: -2.0 for period in PERIODS[-3:]},
        "annual_dividends_paid": dict.fromkeys(PERIODS, -1.0),
        "annual_stock_repurchases": dict.fromkeys(PERIODS, -0.5),
        "annual_stock_issuance": dict.fromkeys(PERIODS, 0.25),
    }
    if include_tax:
        derived["annual_pretax_income"] = dict.fromkeys(PERIODS, 16.0)
        derived["annual_tax_provision"] = dict.fromkeys(PERIODS, 4.0)
    return FundamentalSnapshot(
        ticker="TEST.NS",
        market="INDIA",
        currency="INR",
        sector=sector,
        industry="Fixture",
        as_of_date="2026-08-13",
        fiscal_period_end=PERIODS[-1],
        raw_statements={},
        derived_metrics=derived,
        missing_fields=[],
        eligibility_status="ELIGIBLE",
        eligibility_reasons=[],
        source_freshness={},
    )


def test_phase6_hand_calculated_roic_and_reinvestment_reconcile() -> None:
    result = calculate_capital_returns(_snapshot())

    assert result.status == "available"
    assert result.roic_years == 5
    assert result.rows[0].roic is None
    # NOPAT = 20 * (1 - 4/16) = 15; average invested capital = (100+110)/2.
    assert math.isclose(result.rows[1].nopat or 0.0, 15.0)
    assert math.isclose(result.rows[1].average_invested_capital or 0.0, 105.0)
    assert math.isclose(result.rows[1].roic or 0.0, 15.0 / 105.0)
    assert math.isclose(result.rows[1].reinvestment_rate or 0.0, 10.0 / 15.0)
    assert math.isclose(result.reinvestment_rate or 0.0, 2.0 / 3.0)
    expected_average = sum(15.0 / denominator for denominator in (105, 115, 125, 135, 145)) / 5
    assert math.isclose(result.roic_average or 0.0, expected_average)
    assert math.isclose(
        result.implied_sustainable_growth or 0.0,
        expected_average * 2.0 / 3.0,
    )
    assert result.roic_wacc_spread_low == (result.roic_average or 0.0) - 0.12
    assert result.capital_allocation.capex == 25.0
    assert result.capital_allocation.acquisitions == 6.0
    assert result.capital_allocation.dividends == 5.0
    assert result.capital_allocation.buybacks == 2.5
    assert result.capital_allocation.issuance == 1.25
    assert result.capital_allocation.debt_reduction == 0.0


def test_phase6_missing_tax_uses_visible_india_fallback() -> None:
    result = calculate_capital_returns(_snapshot(include_tax=False))

    assert result.tax_fallback_used is True
    assert result.rows[1].tax_rate == INDIA_STATUTORY_TAX_FALLBACK
    assert "statutory fallback" in result.rows[1].tax_rate_source
    assert any("fallback" in note for note in result.notes)
    assert any(source["name"] == "India tax fallback" for source in result.provenance)


def test_phase6_negative_invested_capital_and_financials_degrade_safely() -> None:
    negative = _snapshot()
    negative.derived_metrics["annual_cash"] = dict.fromkeys(PERIODS, 500.0)
    result = calculate_capital_returns(negative)
    assert result.status == "insufficient"
    assert result.roic_years == 0
    assert all(row.roic is None for row in result.rows)
    assert all("non_positive" in row.status for row in result.rows)

    financial = calculate_capital_returns(_snapshot(sector="Financial Services"))
    assert financial.status == "not_applicable"
    assert financial.rows == []
    assert "financial-sector" in financial.notes[0]


def test_phase6_feature_flag_is_display_only_and_flag_off_is_identical() -> None:
    state = completed_golden_state()
    before_score = content_digest(canonical_scoring_payload(state))
    off = build_retail_report_view(state).to_dict()

    enabled = dict(state)
    enabled["enable_capital_returns"] = True
    on = build_retail_report_view(enabled).to_dict()

    assert off["view_version"] == "retail-view-v3"
    assert all("capital_returns" not in stock for stock in off["stocks"])
    assert on["view_version"] == "retail-view-v4"
    assert all("capital_returns" in stock for stock in on["stocks"])
    assert content_digest(canonical_scoring_payload(enabled)) == before_score

