"""Offline tests for the evidence-first PDF report renderer."""

from __future__ import annotations

import sys
import copy
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

pd = pytest.importorskip("pandas")
pytest.importorskip("reportlab")
pytest.importorskip("matplotlib")

from investment_research.data.fundamental.schemas import (  # noqa: E402
    FundamentalAgentOutput,
    FundamentalSnapshot,
)
from investment_research.orchestration.reports.pdf_report import (  # noqa: E402
    horizon_price_window_days,
    render_pdf_report,
)


def _snapshot(ticker: str) -> FundamentalSnapshot:
    periods = ["2023-03-31", "2024-03-31", "2025-03-31"]
    series = lambda base: {period: base * (1.0 + 0.1 * idx) for idx, period in enumerate(periods)}  # noqa: E731
    return FundamentalSnapshot(
        ticker=ticker,
        market="INDIA",
        currency="INR",
        sector="Technology",
        industry="IT Services",
        as_of_date="2026-07-22",
        fiscal_period_end=periods[-1],
        raw_statements={},
        derived_metrics={
            "annual_revenue": series(2.4e12),
            "annual_net_income": series(4.5e11),
            "annual_free_cash_flow": series(4.1e11),
            "annual_total_assets": series(1.5e12),
            "annual_total_liabilities": series(5.0e11),
            "annual_equity": series(1.0e12),
            "annual_total_debt": series(8.0e10),
            "annual_cash": series(6.0e10),
        },
        missing_fields=[],
        eligibility_status="ELIGIBLE",
        eligibility_reasons=[],
        source_freshness={"annual_statement_age_days": 113},
    )


def _output(ticker: str) -> FundamentalAgentOutput:
    return FundamentalAgentOutput(
        ticker=ticker,
        market="INDIA",
        currency="INR",
        as_of_date="2026-07-22",
        fiscal_period_end="2025-03-31",
        eligibility_status="ELIGIBLE",
        data_quality_score=90.0,
        timestamp="2026-07-22T00:00:00Z",
        alpha_score=73.5,
        raw_quality_score=8.1,
        raw_growth_score=6.4,
        raw_safety_score=7.9,
        raw_valuation_score=5.2,
        top_drivers=[("Quality", 17.0), ("Safety", 15.5), ("Growth", 12.0)],
        red_flags=["Current ratio is below 1.0."],
        key_metrics={"roe": 0.42, "debt_to_equity": 0.08, "pe_ratio": 27.5},
        confidence="medium",
        peer_group_type="sector",
        peer_group_label="Technology",
        peer_count=7,
        annual_statement_age_days=113,
        evidence=[
            {
                "metric": "Return on equity",
                "value": 0.42,
                "peer_median": 0.18,
                "impact": "positive",
                "note": "Better than peer median.",
            },
            {
                "metric": "Debt to equity",
                "value": 0.08,
                "peer_median": 0.35,
                "impact": "positive",
                "note": "Better than peer median.",
            },
        ],
    )


def _payload(ticker: str) -> dict:
    return {
        "source_name": "exa",
        "title": f"{ticker} wins large multi-year deal",
        "body": "The company announced a significant contract expansion.",
        "canonical_url": "https://example.com/news/deal",
        "published_at": "2026-07-20T10:00:00+00:00",
    }


def _price_fetcher(symbol: str, start: str, end: str):
    index = pd.date_range(end=datetime(2026, 7, 22, tzinfo=timezone.utc), periods=120, freq="D")
    return pd.DataFrame({"close": [100.0 + 0.3 * idx for idx in range(len(index))]}, index=index)


def _state() -> dict:
    ticker = "TCS.NS"
    return {
        "run_id": "test-run",
        "as_of_date": "2026-07-22",
        "horizon": "long_term",
        "market": "INDIA",
        "tickers": [ticker],
        "fundamental_snapshots": [_snapshot(ticker)],
        "fundamental_outputs": [_output(ticker)],
        "sentiment_outputs": {
            ticker: {
                "composite_score": 0.62,
                "conviction": 0.4,
                "modalities": {"news": {"score": 0.62, "confidence": 0.8, "sample_size": 4}},
                "interpretability_drivers": ["Positive coverage of a new large deal."],
            }
        },
        "text_corpus_stream": {ticker: [_payload(ticker)]},
        "ownership_overlays": {},
        "combined_recommendations": [
            {
                "ticker": ticker,
                "final_label": "STRONG BUY",
                "raw_label": "STRONG BUY",
                "published_label": "STRONG BUY",
                "base_label": "STRONG BUY",
                "combined_score": 74.2,
                "adjusted_confidence": "medium",
                "confidence_assessment": {
                    "label": "moderate",
                    "evidence_sufficiency": 0.74,
                    "signal_agreement": 0.58,
                    "n_signals": 3,
                    "components": [
                        {
                            "label": "Fundamental data quality",
                            "weight": 0.25,
                            "score": 0.9,
                            "contribution": 0.225,
                            "status": "90/100",
                        }
                    ],
                },
                "score_contributions": [
                    {
                        "key": "fundamental_base",
                        "points": 73.5,
                        "reason": "Fundamental alpha score.",
                    },
                    {
                        "key": "sentiment_adjustment",
                        "points": 0.7,
                        "reason": "Positive evidence.",
                    },
                ],
                "boundary_distances": {
                    "next_upgrade_label": None,
                    "next_upgrade_points": None,
                    "next_downgrade_label": "BUY",
                    "next_downgrade_points": 9.2,
                },
                "near_boundary": False,
                "label_policy_reason": "Raw label agrees with the published label.",
                "modifiers": ["Fundamental score 73.5/100 sets the base label."],
                "risk_warnings": ["Current ratio is below 1.0."],
                "confidence_components": {"fundamental_data": "high"},
            }
        ],
        "regime_output": {
            "overall_regime": "MIXED",
            "equity_trend_regime": "UPTREND",
            "volatility_regime": "NORMAL",
            "rate_regime": "NEUTRAL",
            "macro_growth_regime": "STABLE",
            "subregime_coverage": 0.5,
            "drivers": ["Benchmark above its 200-day average."],
        },
        "recommendation_evidence_context": {"model_available": True, "model_status": "live"},
        "news_digest": {
            ticker: _digest(ticker),
        },
        "diagnostics": ["test diagnostic"],
        "errors": {},
    }


def _multi_state(count: int = 3) -> dict:
    state = _state()
    base_rec = state["combined_recommendations"][0]
    tickers = [f"TEST{index + 1}.NS" for index in range(count)]
    state["tickers"] = tickers
    state["fundamental_snapshots"] = [_snapshot(ticker) for ticker in tickers]
    state["fundamental_outputs"] = [_output(ticker) for ticker in tickers]
    state["sentiment_outputs"] = {}
    state["text_corpus_stream"] = {}
    state["combined_recommendations"] = []
    state["news_digest"] = {}
    for index, ticker in enumerate(tickers):
        sentiment = {
            "composite_score": 0.62 - index * 0.15,
            "conviction": 0.4,
            "modalities": {
                "news": {
                    "score": 0.62 - index * 0.15,
                    "confidence": 0.8,
                    "sample_size": 4,
                }
            },
            "interpretability_drivers": [f"Recent coverage for {ticker} was mixed but informative."],
        }
        state["sentiment_outputs"][ticker] = sentiment
        state["text_corpus_stream"][ticker] = [_payload(ticker)]
        recommendation = copy.deepcopy(base_rec)
        recommendation["ticker"] = ticker
        recommendation["combined_score"] = 74.2 - index * 8.0
        recommendation["published_label"] = "STRONG BUY" if index == 0 else "BUY"
        recommendation["raw_label"] = recommendation["published_label"]
        recommendation["final_label"] = recommendation["published_label"]
        state["combined_recommendations"].append(recommendation)
        state["news_digest"][ticker] = _digest(ticker)
    return state


def _pdf_page_count(path: Path) -> int | None:
    if not shutil.which("pdfinfo"):
        return None
    output = subprocess.run(
        ["pdfinfo", str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    for line in output.splitlines():
        if line.startswith("Pages:"):
            return int(line.split(":", 1)[1].strip())
    return None


def _digest(ticker: str):
    from investment_research.orchestration.reports.news_digest import (
        DigestItem,
        TickerNewsDigest,
    )

    items = [
        DigestItem(
            category="core",
            category_label="Earnings & results",
            headline=f"{ticker} Q2 profit beats estimates",
            excerpt="Net profit rose 18% year over year to ₹1,000 crore on strong services demand.",
            source="reuters.com",
            published_at=datetime(2026, 7, 18, tzinfo=timezone.utc),
            url="https://reuters.com/news/earnings",
            credibility=0.85,
            is_summary=True,
        ),
        DigestItem(
            category="orders_deals",
            category_label="Orders, deals & partnerships",
            headline=f"{ticker} signs multi-year cloud deal",
            excerpt="The company announced a large multi-year infrastructure contract.",
            source="bloomberg.com",
            published_at=datetime(2026, 7, 15, tzinfo=timezone.utc),
            url="https://bloomberg.com/news/deal",
            credibility=0.9,
            is_summary=False,
        ),
    ]
    return TickerNewsDigest(
        ticker=ticker,
        items=items,
        category_counts={"core": 1, "orders_deals": 1},
        article_count=2,
        source_count=2,
        window_days=45,
        date_range="2026-07-15 → 2026-07-18",
        status="loaded",
    )


def test_horizon_windows() -> None:
    assert horizon_price_window_days("long_term")[0] == 5 * 365
    assert horizon_price_window_days("short_term")[0] == 183
    assert horizon_price_window_days("")[1] == "1 year"


def test_render_pdf_report(tmp_path: Path) -> None:
    path = render_pdf_report(
        _state(),
        tmp_path / "report.pdf",
        price_fetcher=_price_fetcher,
        audience="retail",
    )
    data = path.read_bytes()
    assert data[:5] == b"%PDF-"
    assert len(data) > 20_000  # charts embedded, not an empty shell
    if shutil.which("pdftotext"):
        text = subprocess.run(
            ["pdftotext", str(path), "-"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert "Stock Research - Simple Report" in text
        assert "How strong is the evidence, and what could change?" in text
        assert "Research only - not investment advice" in text
        assert "fundamental_base" not in text
        assert "RISK_OFF" not in text
    page_count = _pdf_page_count(path)
    if page_count is not None:
        assert page_count == 3


def test_analyst_report_adds_complete_appendix(tmp_path: Path) -> None:
    path = render_pdf_report(
        _state(),
        tmp_path / "analyst.pdf",
        price_fetcher=_price_fetcher,
        audience="analyst",
    )
    assert path.read_bytes()[:5] == b"%PDF-"
    if shutil.which("pdftotext"):
        text = subprocess.run(
            ["pdftotext", str(path), "-"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert "Detailed Evidence Appendix" in text
        assert "Raw market regime" in text
        assert "fundamental_base" in text
        assert "Terminology and Methodology" in text


def test_three_ticker_retail_report_stays_within_page_budget(tmp_path: Path) -> None:
    path = render_pdf_report(
        _multi_state(3),
        tmp_path / "three-ticker.pdf",
        price_fetcher=_price_fetcher,
        audience="retail",
    )
    page_count = _pdf_page_count(path)
    if page_count is not None:
        assert page_count <= 8


def test_render_pdf_report_survives_missing_sections(tmp_path: Path) -> None:
    state = _state()
    state["sentiment_outputs"] = {}
    state["combined_recommendations"] = []
    state["regime_output"] = None
    state["fundamental_snapshots"] = []

    def _failing_fetcher(symbol: str, start: str, end: str):
        raise RuntimeError("offline")

    path = render_pdf_report(state, tmp_path / "sparse.pdf", price_fetcher=_failing_fetcher)
    assert path.read_bytes()[:5] == b"%PDF-"
