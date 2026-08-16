from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pandas as pd

from investment_research.orchestration.reports.report_evidence import (
    REPORT_PRICE_LOOKBACK_DAYS,
    load_india_report_evidence,
)
from investment_research.orchestration.reports.retail_view import build_retail_report_view
from investment_research.pipeline.manifest import (
    build_manifest,
    canonical_scoring_payload,
    content_digest,
)
from investment_research.pipeline.replay import state_from_manifest
from tests.report_golden_fixture import completed_golden_state


def _history(*, adjusted: bool = True, years: int = 6, growth: float = 0.0004) -> pd.DataFrame:
    index = pd.date_range(
        end="2026-08-12",
        periods=years * 365 + 3,
        freq="D",
    )
    values = pd.Series(
        [100.0 * ((1.0 + growth) ** offset) for offset in range(len(index))],
        index=index,
    )
    frame = pd.DataFrame({"Close": values * 2.0, "Adj Close": values})
    if not adjusted:
        frame.loc[frame.index[10], "Adj Close"] = None
    frame.attrs["price_source"] = "fixture:pit_prices"
    return frame


def _scorecard_state() -> dict:
    state = completed_golden_state()
    state["price_frames"] = {"TCS.NS": _history()}
    state["benchmark_price_frame"] = _history(growth=0.0002).drop(columns=["Adj Close"])
    state["benchmark_price_frame"].attrs["price_source"] = "fixture:NIFTY 50"
    state["company_profiles"] = {
        "TCS.NS": {
            "profile": {
                "companyDescription": "TCS provides sourced technology services.",
                "revenueMix": [
                    {"segment": "Banking", "share": 42.0, "period": "2026-03-31"},
                    {"segment": "Manufacturing", "share": 18.0, "period": "2026-03-31"},
                ],
            },
            "source": "exchange_filing",
            "observed_at": "2026-04-20T00:00:00+00:00",
        }
    }
    state["news_digest"] = {
        "TCS.NS": {
            "items": [
                {
                    "category_label": "Earnings & results",
                    "headline": "TCS files annual results",
                    "excerpt": "The filing reported the latest annual financial results.",
                    "source": "nseindia.com",
                    "published_date": "2026-04-20",
                    "url": "https://nseindia.com/example",
                },
                {
                    "category_label": "General company news",
                    "headline": "Internal-only item",
                    "excerpt": "This item has no public link but retains source provenance.",
                    "source": "stored-filing",
                    "published_date": "2026-04-19",
                    "url": "internal://filing/1",
                },
            ]
        }
    }
    return state


def test_phase5_builds_price_business_trend_and_development_views() -> None:
    view = build_retail_report_view(_scorecard_state())
    stock = next(item for item in view.stocks if item.ticker == "TCS.NS")

    assert view.view_version == "retail-view-v3"
    assert stock.price_facts.price_basis == "adjusted_close"
    assert stock.price_facts.return_1y is not None
    assert stock.price_facts.return_3y is not None
    assert stock.price_facts.return_5y is not None
    assert stock.price_facts.benchmark_return_5y is not None
    assert stock.price_facts.excess_return_5y is not None
    assert stock.price_facts.source == "fixture:pit_prices"
    assert stock.business_profile.description_source == "exchange_filing"
    assert [row.segment for row in stock.business_profile.revenue_mix] == [
        "Banking",
        "Manufacturing",
    ]
    assert stock.business_profile.revenue_mix[0].share == 0.42
    assert len(stock.financial_trends.rows) == 3
    assert stock.financial_trends.rows[0].ebitda_margin is None
    assert stock.financial_trends.availability_status == "partial"
    assert len(stock.recent_developments) == 2
    assert stock.recent_developments[0].url.startswith("https://")
    assert stock.recent_developments[1].url == ""
    assert "bounded modifier" in stock.recent_developments_note


def test_phase5_partial_adjustments_use_raw_close_and_short_benchmark_fails_closed() -> None:
    state = _scorecard_state()
    state["price_frames"]["TCS.NS"] = _history(adjusted=False)
    state["benchmark_price_frame"] = _history(years=1).drop(columns=["Adj Close"])

    stock = next(
        item for item in build_retail_report_view(state).stocks if item.ticker == "TCS.NS"
    )
    facts = stock.price_facts
    assert facts.price_basis == "raw_close"
    assert facts.return_kind.startswith("Price return")
    assert facts.return_5y is not None
    assert facts.benchmark_return_3y is None
    assert facts.benchmark_return_5y is None
    assert facts.excess_return_5y is None
    assert facts.availability_status == "partial"
    assert "PIT benchmark store" in facts.note


def test_phase5_report_evidence_round_trips_without_changing_scores() -> None:
    state = _scorecard_state()
    scoring_digest = content_digest(canonical_scoring_payload(state))
    manifest = build_manifest(state, source_status={"india_ingestion": {}})
    restored = state_from_manifest(manifest, run_id="phase5-replay")

    assert content_digest(canonical_scoring_payload(state)) == scoring_digest
    assert restored["company_profiles"] == state["company_profiles"]
    assert list(restored["price_frames"]["TCS.NS"].columns) == ["Close", "Adj Close"]
    assert len(restored["price_frames"]["TCS.NS"]) == len(state["price_frames"]["TCS.NS"])
    assert len(restored["benchmark_price_frame"]) == len(state["benchmark_price_frame"])


def test_phase5_repository_loader_requests_six_year_pit_window() -> None:
    calls: list[tuple[str, datetime, datetime]] = []

    class CompanyRepo:
        engine = object()

        def latest_snapshot(self, ticker: str, *, known_by: datetime):
            return SimpleNamespace(
                profile={"companyDescription": f"{ticker} description"},
                source="fixture",
                observed_at=known_by,
                available_at=known_by,
                currency="INR",
                market_cap=123.0,
            )

    class PriceAdapter:
        def history(self, ticker: str, start: datetime, end: datetime, *, known_by: datetime):
            calls.append((ticker, start, end))
            return _history()

    class MarketRepo:
        def daily_index_bars(self, code: str, start: datetime, end: datetime, *, known_by: datetime):
            return [
                SimpleNamespace(
                    session_date=date(2026, 8, 11),
                    open=100.0,
                    high=101.0,
                    low=99.0,
                    close=100.5,
                )
            ]

    evidence = load_india_report_evidence(
        ["TCS.NS"],
        as_of_date="2026-08-12",
        company_repository=CompanyRepo(),  # type: ignore[arg-type]
        market_repository=MarketRepo(),  # type: ignore[arg-type]
        price_adapter=PriceAdapter(),  # type: ignore[arg-type]
    )

    assert evidence.company_profiles["TCS.NS"]["source"] == "fixture"
    assert "TCS.NS" in evidence.price_frames
    assert evidence.benchmark_price_frame is not None
    assert calls[0][2] - calls[0][1] >= pd.Timedelta(days=REPORT_PRICE_LOOKBACK_DAYS)
