"""Phase 2 peer-reference membership, quality, and suppression gates."""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd

from investment_research.analysis.fundamental.score_engine import score_feature_rows
from investment_research.data.ingestion.peer_refresh import materialize_india_peer_snapshots
from investment_research.analysis.fundamental.dimensions import DIMENSION_METRICS
from investment_research.contracts.fundamentals import FundamentalSnapshot
from investment_research.pipeline.nodes.combiner_node import combiner_node


def _row(ticker: str, sector: str, value: float, *, market: str = "INDIA") -> dict:
    row = {
        "ticker": ticker,
        "market": market,
        "sector": sector,
        "currency": "INR",
        "as_of_date": "2026-08-13",
        "fiscal_period_end": "2026-03-31",
        "eligibility_status": "ELIGIBLE",
        "eligibility_reasons": [],
        "data_quality_score": 90.0,
        "source_freshness": {"annual_statement_age_days": 135},
    }
    for metrics in DIMENSION_METRICS.values():
        for offset, metric in enumerate(metrics):
            row[metric] = value + offset * 0.001
    return row


def _by_ticker(rows: list[dict]) -> dict[str, dict]:
    return {row["ticker"]: row for row in rows}


def test_market_fallback_contains_robust_sector_stocks_and_is_order_invariant() -> None:
    features = [
        *[_row(f"TECH{index:02d}.NS", "Information Technology", float(index)) for index in range(15)],
        _row("UTILITY.NS", "Energy", 100.0),
    ]
    first = _by_ticker(score_feature_rows(features))
    second = _by_ticker(score_feature_rows(list(reversed(features))))
    fallback = first["UTILITY.NS"]

    assert fallback["peer_quality"] == "market_fallback"
    assert fallback["peer_count"] == 16
    assert "TECH00.NS" in fallback["peer_reference_tickers"]
    assert "TECH14.NS" in fallback["peer_reference_tickers"]
    assert fallback["peer_reference_tickers"] == second["UTILITY.NS"]["peer_reference_tickers"]
    assert fallback["metric_scores"] == second["UTILITY.NS"]["metric_scores"]
    assert fallback["alpha_score"] == second["UTILITY.NS"]["alpha_score"]


def test_valuation_is_withheld_for_thin_sector_and_market_fallback() -> None:
    features = [
        *[_row(f"TECH{index:02d}.NS", "Information Technology", float(index)) for index in range(15)],
        *[_row(f"AUTO{index:02d}.NS", "Automobiles", 30.0 + index) for index in range(5)],
        _row("UTILITY.NS", "Energy", 100.0),
    ]
    scored = _by_ticker(score_feature_rows(features))

    robust = scored["TECH00.NS"]
    thin = scored["AUTO00.NS"]
    fallback = scored["UTILITY.NS"]
    assert robust["peer_quality"] == "sector_robust"
    assert "pe_ratio" in robust["metric_scores"]
    assert thin["peer_quality"] == "sector_thin"
    assert thin["raw_valuation_score"] == 0.0
    assert "valuation" in thin["suppressed_dimensions"]
    assert not (set(thin["metric_scores"]) & set(DIMENSION_METRICS["valuation"]))
    assert fallback["raw_valuation_score"] == 0.0
    assert "valuation" in fallback["suppressed_dimensions"]


def test_fewer_than_ten_market_references_produces_no_comparative_score() -> None:
    scored = score_feature_rows(
        [_row(f"ONLY{index}.NS", "Energy", float(index)) for index in range(9)]
    )

    assert all(row["peer_quality"] == "insufficient" for row in scored)
    assert all(row["eligibility_status"] == "INSUFFICIENT_PEERS" for row in scored)
    assert all(row["alpha_score"] == 0.0 for row in scored)
    assert all(row["usable_dimensions"] == [] for row in scored)


def test_insufficient_peer_output_cannot_become_a_recommendation() -> None:
    class Engine:
        def run(self, *, fundamental_outputs, **_kwargs):
            assert fundamental_outputs == []
            return []

    result = combiner_node({
        "tickers": [],
        "fundamental_outputs": [
            SimpleNamespace(
                ticker="ONLY.NS",
                eligibility_status="INSUFFICIENT_PEERS",
                red_flags=["Only 9 usable market references."],
            )
        ],
        "combiner_engine": Engine(),
        "errors": {},
    })

    assert result["combined_recommendations"] == []
    assert result["errors"]["ONLY.NS"] == [
        "eligibility: INSUFFICIENT_PEERS - Only 9 usable market references."
    ]


def test_duplicate_ticker_rows_are_deduplicated_deterministically() -> None:
    older = _row("DUP.NS", "Energy", 1.0)
    older["as_of_date"] = "2026-08-12"
    newer = _row("DUP.NS", "Energy", 2.0)
    others = [_row(f"REF{index}.NS", "Energy", float(index + 3)) for index in range(14)]

    scored = score_feature_rows([older, *others, newer])

    assert [row["ticker"] for row in scored].count("DUP.NS") == 1
    assert _by_ticker(scored)["DUP.NS"]["as_of_date"] == "2026-08-13"


def test_scheduled_india_materializer_records_supported_universe_coverage(tmp_path) -> None:
    tickers = [f"TECH{index:02d}.NS" for index in range(15)] + [
        f"BANK{index:02d}.NS" for index in range(5)
    ]
    snapshots = [
        FundamentalSnapshot(
            ticker=ticker,
            market="INDIA",
            currency="INR",
            sector="Information Technology" if ticker.startswith("TECH") else "Banks",
            industry="Fixture",
            as_of_date="2026-08-13",
            fiscal_period_end="2026-03-31",
            raw_statements={},
            derived_metrics={},
            missing_fields=[],
            eligibility_status="ELIGIBLE",
            eligibility_reasons=[],
            source_freshness={"effective_statement_age_days": 135},
        )
        for ticker in tickers
    ]

    class Adapter:
        def snapshots(self, requested, *, known_by):
            assert requested == sorted(tickers)
            return list(snapshots)

    class Store:
        def __init__(self):
            self.saved = []

        def save_snapshot(self, snapshot):
            self.saved.append(snapshot.ticker)

    store = Store()
    report = materialize_india_peer_snapshots(
        db_path=tmp_path / "unused.sqlite",
        as_of_date="2026-08-13",
        tickers=tickers,
        adapter=Adapter(),
        snapshot_store=store,
    )

    assert report.passed
    assert report.requested == 20
    assert report.materialized == 20
    assert report.peer_quality_counts == {"sector_robust": 15, "sector_thin": 5}
    assert report.ticker_status["BANK00.NS"]["reason"] == "valuation rank withheld"
    assert store.saved == tickers


def test_coverage_counts_pit_membership_sector_even_when_snapshot_is_missing(tmp_path) -> None:
    membership_path = tmp_path / "membership.parquet"
    pd.DataFrame([
        {
            "ticker": "TECH.NS",
            "sector": "Information Technology",
            "industry": "IT Services",
            "index_name": "NIFTY 500",
            "effective_from": "2020-01-01",
            "effective_to": None,
        },
        {
            "ticker": "BANK.NS",
            "sector": "Financial Services",
            "industry": "Private Sector Bank",
            "index_name": "NIFTY 500",
            "effective_from": "2020-01-01",
            "effective_to": None,
        },
    ]).to_parquet(membership_path, index=False)
    snapshot = FundamentalSnapshot(
        ticker="TECH.NS",
        market="INDIA",
        currency="INR",
        sector="Sector not classified",
        industry="IT Services",
        as_of_date="2026-08-13",
        fiscal_period_end="2026-03-31",
        raw_statements={},
        derived_metrics={},
        missing_fields=[],
        eligibility_status="ELIGIBLE",
        eligibility_reasons=[],
        source_freshness={"effective_statement_age_days": 135},
    )

    class Adapter:
        def snapshots(self, requested, *, known_by):
            assert requested == ["BANK.NS", "TECH.NS"]
            return [snapshot]

    class Store:
        def save_snapshot(self, _snapshot):
            return None

    report = materialize_india_peer_snapshots(
        db_path=tmp_path / "unused.sqlite",
        as_of_date="2026-08-13",
        membership_path=membership_path,
        adapter=Adapter(),
        snapshot_store=Store(),
    )

    assert report.classified_sectors == 2
    assert report.materialized == 1
    assert report.ticker_status["BANK.NS"]["sector"] == "Banks"
    assert report.gates["classified_sector_coverage"]["passed"] is True
    assert report.gates["eligible_fresh_snapshot_coverage"]["passed"] is False
    assert snapshot.sector == "Information Technology"
    assert snapshot.field_provenance["sector"]["source"] == "pit_membership"
