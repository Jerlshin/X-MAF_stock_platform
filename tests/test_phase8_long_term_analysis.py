from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pandas as pd

from investment_research.analysis.ownership.signals import OwnershipRiskOverlay
from investment_research.orchestration.reports.layered_pdf_report import render_layered_pdf_report
from investment_research.orchestration.reports.retail_view import build_retail_report_view
from investment_research.pipeline.manifest import (
    build_manifest,
    canonical_scoring_payload,
    content_digest,
)
from investment_research.pipeline.replay import state_from_manifest
from tests.report_golden_fixture import completed_golden_state


PERIODS = [f"{year}-03-31" for year in range(2020, 2026)]


def _prices(growth: float = 0.00025) -> pd.DataFrame:
    index = pd.date_range("2020-01-01", "2026-08-12", freq="D")
    values = pd.Series(
        [100.0 * ((1.0 + growth) ** offset) for offset in range(len(index))],
        index=index,
    )
    frame = pd.DataFrame({"Close": values, "Adj Close": values})
    frame.attrs["price_source"] = "fixture:pit_price"
    return frame


def _phase8_state() -> dict:
    state = completed_golden_state()
    state["enable_phase8_analysis"] = True
    state["price_frames"] = {ticker: _prices() for ticker in state["tickers"]}
    state["benchmark_price_frame"] = _prices(growth=0.00015).drop(columns=["Adj Close"])
    state["benchmark_price_frame"].attrs["price_source"] = "fixture:NIFTY 50"
    state["company_profiles"] = {
        ticker: {
            "profile": {"companyDescription": f"{ticker} sourced business description."},
            "source": "fixture:exchange_filing",
            "observed_at": "2026-04-20T00:00:00+00:00",
        }
        for ticker in state["tickers"]
    }
    state["ownership_overlays"] = {
        "TCS.NS": OwnershipRiskOverlay(
            ticker="TCS.NS",
            decision_date="2026-08-12",
            latest_as_of_date="2026-06-30",
            latest_filing_date="2026-07-20",
            promoter_pct=71.5,
            promoter_holding_change_qoq=-0.2,
            promoter_pledge_pct=0.0,
            promoter_pledge_change_qoq=0.0,
            net_bulk_deal_flow_30d=1000.0,
            bulk_deal_count_30d=2,
            evidence_urls=("https://nseindia.com/filing/tcs", "internal://must-not-render"),
        )
    }
    state["news_digest"] = {
        "TCS.NS": {
            "items": [{
                "category_label": "Earnings & results",
                "headline": "TCS files annual results",
                "excerpt": "The filing reported annual revenue and cash flow.",
                "source": "nseindia.com",
                "published_date": "2026-04-20",
                "url": "https://nseindia.com/filing/tcs-results",
            }]
        }
    }
    for snapshot in state["fundamental_snapshots"]:
        values = {
            period: 100.0 + 10.0 * index
            for index, period in enumerate(PERIODS)
        }
        snapshot.derived_metrics.update({
            "annual_revenue": {period: value * 10.0 for period, value in values.items()},
            "annual_operating_income": {period: value * 2.0 for period, value in values.items()},
            "annual_pretax_income": {period: value * 1.8 for period, value in values.items()},
            "annual_tax_provision": {period: value * 0.45 for period, value in values.items()},
            "annual_net_income": {period: value * 1.2 for period, value in values.items()},
            "annual_free_cash_flow": {period: value for period, value in values.items()},
            "annual_operating_cash_flow": {period: value * 1.2 for period, value in values.items()},
            "annual_capex": {period: -value * 0.2 for period, value in values.items()},
            "annual_total_debt": {period: 100.0 for period in PERIODS},
            "annual_equity": {period: 500.0 + 15.0 * index for index, period in enumerate(PERIODS)},
            "annual_cash": {period: 50.0 for period in PERIODS},
            "market_cap": 1_000.0,
        })
        snapshot.fiscal_period_end = PERIODS[-1]
    return state


def test_phase8_builds_moat_governance_thesis_and_section_evidence() -> None:
    state = _phase8_state()
    view = build_retail_report_view(state)
    stock = next(item for item in view.stocks if item.ticker == "TCS.NS")
    analysis = stock.long_term_analysis

    assert view.view_version == "retail-view-v6"
    assert analysis is not None
    assert analysis.policy_version == "long-term-analysis-v1"
    assert analysis.moat_proxy.status == "available"
    assert analysis.moat_proxy.label in {"Moderate proxy", "Strong proxy"}
    capex = next(item for item in analysis.moat_proxy.components if item.key == "capex_intensity")
    assert capex.scored is False
    assert "sector-dependent" in capex.note
    assert analysis.governance.status == "available"
    assert analysis.governance.promoter_holding == 71.5
    assert analysis.governance.source_urls == ["https://nseindia.com/filing/tcs"]
    assert "unscored" in analysis.governance.notes[0]
    assert len(analysis.thesis.drivers) == 3
    assert [item.name for item in analysis.thesis.scenarios] == ["bear", "base", "bull"]
    assert len(analysis.thesis.falsifiers) == 3
    assert len(analysis.section_evidence) == 10


def test_phase8_scenarios_reconcile_to_separate_valuation_cases() -> None:
    stock = next(
        item for item in build_retail_report_view(_phase8_state()).stocks
        if item.ticker == "TCS.NS"
    )
    analysis = stock.long_term_analysis
    assert analysis is not None and stock.valuation is not None
    assert [item.fair_value_per_share for item in analysis.thesis.scenarios] == [
        item.fair_value_per_share for item in stock.valuation.scenarios
    ]
    assert "not forecasts" in analysis.thesis.notes[0]


def test_phase8_negative_roic_spread_uses_non_contradictory_wording() -> None:
    state = _phase8_state()
    snapshot = next(
        item for item in state["fundamental_snapshots"]
        if item.ticker == "TCS.NS"
    )
    snapshot.derived_metrics["annual_operating_income"] = {
        period: 1.0 for period in PERIODS
    }
    snapshot.derived_metrics["annual_total_debt"] = {
        period: 10_000.0 for period in PERIODS
    }
    snapshot.derived_metrics["annual_equity"] = {
        period: 10_000.0 for period in PERIODS
    }
    stock = next(
        item for item in build_retail_report_view(state).stocks
        if item.ticker == "TCS.NS"
    )
    thesis = stock.long_term_analysis.thesis.one_line_thesis
    assert "ROIC trails" in thesis
    assert "clears the conservative WACC bound by -" not in thesis


def test_phase8_section_status_is_independent_of_missing_news() -> None:
    state = _phase8_state()
    baseline_stock = next(
        item for item in build_retail_report_view(state).stocks
        if item.ticker == "TCS.NS"
    )
    baseline_sections = {
        item.key: item.status
        for item in baseline_stock.long_term_analysis.section_evidence
    }
    state["news_digest"] = {}
    stock = next(
        item for item in build_retail_report_view(state).stocks
        if item.ticker == "TCS.NS"
    )
    sections = {item.key: item for item in stock.long_term_analysis.section_evidence}
    assert sections["developments"].status == "unavailable"
    assert sections["financial_trends"].status == baseline_sections["financial_trends"]
    assert sections["capital_returns"].status == baseline_sections["capital_returns"]
    assert sections["financial_trends"].status in {"available", "partial"}
    assert sections["capital_returns"].status == "available"


def test_phase8_financial_sector_methods_fail_closed() -> None:
    stock = next(
        item for item in build_retail_report_view(_phase8_state()).stocks
        if item.ticker == "HDFCBANK.NS"
    )
    analysis = stock.long_term_analysis
    assert analysis is not None
    assert analysis.moat_proxy.status == "not_applicable"
    assert stock.capital_returns.status == "not_applicable"
    assert stock.valuation.status == "not_applicable"
    sections = {item.key: item.status for item in analysis.section_evidence}
    assert sections["moat"] == "not_applicable"
    assert sections["valuation"] == "not_applicable"


def test_phase8_feature_flag_is_display_only_and_manifest_safe() -> None:
    state = _phase8_state()
    state.pop("enable_phase8_analysis")
    before = content_digest(canonical_scoring_payload(state))
    off = build_retail_report_view(state).to_dict()
    state["enable_phase8_analysis"] = True
    on = build_retail_report_view(state).to_dict()

    assert off["view_version"] == "retail-view-v3"
    assert all("long_term_analysis" not in stock for stock in off["stocks"])
    assert on["view_version"] == "retail-view-v6"
    assert all("long_term_analysis" in stock for stock in on["stocks"])
    assert content_digest(canonical_scoring_payload(state)) == before
    manifest = build_manifest(state, source_status={"india_ingestion": {}})
    restored = state_from_manifest(manifest, run_id="phase8-replay")
    assert manifest.bundle.enable_phase8_analysis is True
    assert restored["enable_phase8_analysis"] is True


def test_phase8_final_report_structure_renders_without_internal_links(tmp_path: Path) -> None:
    path = render_layered_pdf_report(
        _phase8_state(),
        tmp_path / "phase8-retail.pdf",
        audience="retail",
    )
    assert path.read_bytes()[:5] == b"%PDF-"
    if shutil.which("pdftotext"):
        text = subprocess.run(
            ["pdftotext", str(path), "-"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        for heading in (
            "Business, revenue mix, price and benchmark",
            "Industry position and quantitative moat proxy",
            "Returns on capital and reinvestment",
            "Valuation and sensitivities",
            "Thesis-breaking risks and governance",
            "Score and evidence reconciliation",
            "Sources and disclosures",
        ):
            assert heading in text
        assert "internal://must-not-render" not in text
