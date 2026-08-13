from __future__ import annotations

import math

from investment_research.data.fundamental.schemas import FundamentalSnapshot
from investment_research.orchestration.reports.capital_returns import calculate_capital_returns
from investment_research.orchestration.reports.retail_view import build_retail_report_view
from investment_research.orchestration.reports.valuation import (
    calculate_valuation,
    discounted_cash_flow,
    solve_implied_growth,
)
from investment_research.orchestration.reports.view_models import PriceFactsView
from investment_research.orchestration.run_manifest import canonical_scoring_payload, content_digest
from tests.report_golden_fixture import completed_golden_state


PERIODS = [f"{year}-03-31" for year in range(2020, 2026)]


def _snapshot(*, sector: str = "Information Technology", fcf: list[float] | None = None) -> FundamentalSnapshot:
    fcf_values = fcf or [70.0, 76.0, 82.0, 88.0, 94.0, 100.0]
    return FundamentalSnapshot(
        ticker="VALUE.NS",
        market="INDIA",
        currency="INR",
        sector=sector,
        industry="Fixture",
        as_of_date="2026-08-13",
        fiscal_period_end=PERIODS[-1],
        raw_statements={},
        derived_metrics={
            "annual_operating_income": dict.fromkeys(PERIODS, 30.0),
            "annual_pretax_income": dict.fromkeys(PERIODS, 25.0),
            "annual_tax_provision": dict.fromkeys(PERIODS, 6.25),
            "annual_total_debt": dict.fromkeys(PERIODS, 100.0),
            "annual_equity": {period: 500.0 + 20.0 * index for index, period in enumerate(PERIODS)},
            "annual_cash": dict.fromkeys(PERIODS, 50.0),
            "annual_free_cash_flow": dict(zip(PERIODS, fcf_values)),
            "market_cap": 1_000.0,
        },
        missing_fields=[],
        eligibility_status="ELIGIBLE",
        eligibility_reasons=[],
        source_freshness={},
    )


def _price(price: float = 100.0, market_cap: float = 1_000.0) -> PriceFactsView:
    return PriceFactsView(
        last_price=price,
        market_cap=market_cap,
        as_of_date="2026-08-12",
        price_basis="adjusted_close",
        return_kind="Adjusted-price return",
        availability_status="available",
    )


def test_phase7_reverse_dcf_implied_growth_is_monotonic_with_value() -> None:
    low = solve_implied_growth(1_100.0, 100.0, 0.11, 0.025)
    high = solve_implied_growth(1_600.0, 100.0, 0.11, 0.025)
    assert low is not None and high is not None
    assert high > low


def test_phase7_dcf_sensitivity_directions_are_correct() -> None:
    base = discounted_cash_flow(100.0, 0.05, 0.11, 0.025)
    higher_growth = discounted_cash_flow(100.0, 0.07, 0.11, 0.025)
    higher_discount = discounted_cash_flow(100.0, 0.05, 0.13, 0.025)
    higher_terminal = discounted_cash_flow(100.0, 0.05, 0.11, 0.03)
    assert higher_growth > base
    assert higher_terminal > base
    assert higher_discount < base


def test_phase7_scenarios_reconcile_and_thin_evidence_widens_range() -> None:
    snapshot = _snapshot()
    capital = calculate_capital_returns(snapshot)
    strong = calculate_valuation(snapshot, _price(), capital, evidence_sufficiency=0.90)
    thin = calculate_valuation(snapshot, _price(), capital, evidence_sufficiency=0.30)

    assert strong.status == "available"
    assert strong.policy_version == "valuation-v1"
    assert [item.name for item in strong.scenarios] == ["bear", "base", "bull"]
    assert strong.scenarios[0].fair_value_per_share < strong.scenarios[1].fair_value_per_share
    assert strong.scenarios[1].fair_value_per_share < strong.scenarios[2].fair_value_per_share
    assert len(strong.sensitivity) == 9
    assert thin.required_uncertainty_discount > strong.required_uncertainty_discount
    assert thin.fair_value_low <= strong.fair_value_low
    assert thin.fair_value_high >= strong.fair_value_high
    assert strong.current_price == 100.0
    assert strong.as_of_date == "2026-08-12"
    assert strong.verdict in {
        "Attractive with margin of safety",
        "Near fair value",
        "Demanding",
    }
    assert math.isclose(
        strong.margin_of_safety or 0.0,
        (strong.fair_value_low or 0.0) / 100.0 - 1.0,
    )


def test_phase7_negative_unstable_and_financial_cases_fail_closed() -> None:
    negative = _snapshot(fcf=[70.0, 76.0, 82.0, 88.0, -5.0, -2.0])
    negative_result = calculate_valuation(
        negative,
        _price(),
        calculate_capital_returns(negative),
        evidence_sufficiency=0.8,
    )
    assert negative_result.status == "unavailable"
    assert negative_result.verdict == "Valuation unavailable"

    unstable = _snapshot(fcf=[10.0, 11.0, 12.0, 13.0, 15.0, 40.0])
    unstable_result = calculate_valuation(
        unstable,
        _price(),
        calculate_capital_returns(unstable),
        evidence_sufficiency=0.8,
    )
    assert unstable_result.status == "unavailable"
    assert "unstable" in unstable_result.notes[0]

    financial = _snapshot(sector="Financial Services")
    financial_result = calculate_valuation(
        financial,
        _price(),
        calculate_capital_returns(financial),
        evidence_sufficiency=0.8,
    )
    assert financial_result.status == "not_applicable"


def test_phase7_verdict_is_separate_and_flag_off_remains_identical() -> None:
    state = completed_golden_state()
    before_score = content_digest(canonical_scoring_payload(state))
    off = build_retail_report_view(state).to_dict()

    enabled = dict(state)
    enabled["enable_valuation"] = True
    enabled["price_frames"] = {}
    on = build_retail_report_view(enabled).to_dict()

    assert off["view_version"] == "retail-view-v3"
    assert all("valuation" not in stock for stock in off["stocks"])
    assert on["view_version"] == "retail-view-v5"
    assert all(stock["valuation"]["verdict"] == "Valuation unavailable" for stock in on["stocks"])
    assert content_digest(canonical_scoring_payload(enabled)) == before_score


def test_phase7_discloses_when_annual_free_cash_flow_is_derived() -> None:
    snapshot = _snapshot()
    snapshot.source_freshness["derived_annual_free_cash_flow_periods"] = PERIODS

    result = calculate_valuation(
        snapshot,
        _price(),
        calculate_capital_returns(snapshot),
        evidence_sufficiency=0.8,
    )

    assert result.status == "available"
    assert "operating cash flow less absolute capital expenditure" in result.notes[0]
