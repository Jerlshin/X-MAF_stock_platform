"""Tests for the live LambdaMART feature path and its peer-universe dependency."""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from investment_research.agents.fundamental.lambdamart_feature_contract import (
    MIN_LIVE_FEATURE_COVERAGE,
    LambdamartFeatureContract,
    LambdamartFeatureContractError,
    get_market_contract_config,
    load_lambdamart_feature_contract,
    normalize_contract_market,
)
from investment_research.agents.fundamental.live_lambdamart_feature_builder import (
    build_live_model_frame,
)
from investment_research.agents.fundamental.peer_universe import (
    DEFAULT_PEER_SNAPSHOT_MAX_AGE_DAYS,
    PeerUniverseUnsupported,
    load_cached_peer_snapshots,
    merge_snapshot_universe,
    peer_universe_for_market,
)
from investment_research.data.fundamental.store import SnapshotStore
from investment_research.orchestration.live_runner import resolve_model_feature_frame

from test_live_lambdamart_feature_builder import make_snapshot


SECTORS = ("Technology", "Health Care", "Financials", "Industrials", "Energy")


def dated_snapshot(ticker: str, sector: str, as_of: str):
    snapshot = make_snapshot(ticker, sector)
    snapshot.as_of_date = as_of
    return snapshot


def today_iso() -> str:
    return dt.date.today().isoformat()


class MarketContractResolutionTests(unittest.TestCase):
    def test_markets_resolve_to_distinct_contracts(self):
        us = load_lambdamart_feature_contract("US")
        india = load_lambdamart_feature_contract("INDIA")

        self.assertEqual(len(us.feature_columns), 73)
        self.assertEqual(len(india.feature_columns), 54)

    def test_us_and_india_contracts_share_no_columns(self):
        us = load_lambdamart_feature_contract("US")
        india = load_lambdamart_feature_contract("INDIA")

        # The contracts are disjoint, so scoring against the wrong one cannot be
        # caught by column count alone.
        self.assertEqual(set(us.feature_columns) & set(india.feature_columns), set())

    def test_market_aliases_normalize(self):
        for alias in ("US", "usa", "United_States"):
            self.assertEqual(normalize_contract_market(alias), "US")
        for alias in ("IN", "india", "NSE", "Indian"):
            self.assertEqual(normalize_contract_market(alias), "INDIA")

    def test_unknown_market_is_rejected(self):
        with self.assertRaises(ValueError):
            normalize_contract_market("JP")

    def test_only_us_is_snapshot_derivable(self):
        self.assertTrue(get_market_contract_config("US").snapshot_derivable)
        self.assertFalse(get_market_contract_config("INDIA").snapshot_derivable)

    def test_india_refuses_snapshot_derived_build(self):
        snapshots = [dated_snapshot("RELIANCE.NS", "Energy", today_iso())]

        with self.assertRaises(LambdamartFeatureContractError):
            build_live_model_frame(snapshots, requested_tickers=["RELIANCE.NS"], market="INDIA")


class FeatureCoverageTests(unittest.TestCase):
    def test_coverage_collapses_without_sector_peers(self):
        requested = ["AAA", "BBB", "CCC"]
        snapshots = [dated_snapshot(t, "Technology", today_iso()) for t in requested]

        result = build_live_model_frame(snapshots, requested_tickers=requested, market="US")

        # 42 of 73 features are sector-relative and blank out below the peer floor.
        self.assertLess(result.coverage.min_row_coverage, 0.5)
        self.assertFalse(result.is_scorable())

    def test_coverage_recovers_with_peer_universe(self):
        requested = ["AAA", "BBB", "CCC"]
        snapshots = [dated_snapshot(t, "Technology", today_iso()) for t in requested]
        peers = [
            dated_snapshot(f"P{index}{position}", sector, today_iso())
            for index, sector in enumerate(SECTORS)
            for position in range(8)
        ]

        result = build_live_model_frame(
            snapshots + peers,
            requested_tickers=requested,
            market="US",
        )

        self.assertGreaterEqual(result.coverage.min_row_coverage, MIN_LIVE_FEATURE_COVERAGE)
        self.assertTrue(result.is_scorable())
        self.assertEqual(result.peer_count, len(peers))

    def test_frame_is_narrowed_to_requested_tickers(self):
        requested = ["AAA"]
        peers = [dated_snapshot(f"P{i}", "Technology", today_iso()) for i in range(8)]
        snapshots = [dated_snapshot("AAA", "Technology", today_iso())] + peers

        result = build_live_model_frame(snapshots, requested_tickers=requested, market="US")

        self.assertEqual(sorted(result.frame["ticker"].tolist()), ["AAA"])
        self.assertEqual(result.requested_count, 1)

    def test_missing_requested_ticker_is_reported(self):
        peers = [dated_snapshot(f"P{i}", "Technology", today_iso()) for i in range(8)]

        result = build_live_model_frame(
            peers,
            requested_tickers=["AAA", "P0"],
            market="US",
        )

        self.assertTrue(any("no snapshot for" in item for item in result.diagnostics))


class PeerUniverseTests(unittest.TestCase):
    def test_us_universe_is_large_enough_to_fill_sectors(self):
        universe = peer_universe_for_market("US")

        # Needs to comfortably clear MIN_SECTOR_RELATIVE_PEERS across ~11 sectors.
        self.assertGreater(len(universe), 55)

    def test_india_has_no_snapshot_peer_universe(self):
        with self.assertRaises(PeerUniverseUnsupported):
            peer_universe_for_market("INDIA")

    def test_merge_prefers_freshly_fetched_snapshot(self):
        fresh = dated_snapshot("AAPL", "Technology", today_iso())
        cached = dated_snapshot("AAPL", "Health Care", "2020-01-01")
        other = dated_snapshot("MSFT", "Technology", today_iso())

        merged = merge_snapshot_universe([fresh], [cached, other])

        by_ticker = {snapshot.ticker: snapshot for snapshot in merged}
        self.assertEqual(len(merged), 2)
        self.assertEqual(by_ticker["AAPL"].sector, "Technology")
        self.assertEqual(by_ticker["AAPL"].as_of_date, today_iso())

    def test_stale_peers_are_filtered_out(self):
        stale_day = dt.date.today() - dt.timedelta(days=DEFAULT_PEER_SNAPSHOT_MAX_AGE_DAYS + 10)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache.sqlite"
            store = SnapshotStore(str(db_path))
            store.save_snapshot(dated_snapshot("AAPL", "Technology", stale_day.isoformat()))
            store.save_snapshot(dated_snapshot("MSFT", "Technology", today_iso()))

            loaded = load_cached_peer_snapshots(
                market="US",
                db_path=db_path,
                peer_tickers=["AAPL", "MSFT"],
            )

        self.assertEqual([snapshot.ticker for snapshot in loaded], ["MSFT"])

    def test_requested_tickers_are_excluded_from_peers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache.sqlite"
            store = SnapshotStore(str(db_path))
            store.save_snapshot(dated_snapshot("AAPL", "Technology", today_iso()))
            store.save_snapshot(dated_snapshot("MSFT", "Technology", today_iso()))

            loaded = load_cached_peer_snapshots(
                market="US",
                db_path=db_path,
                peer_tickers=["AAPL", "MSFT"],
                exclude_tickers=["AAPL"],
            )

        self.assertEqual([snapshot.ticker for snapshot in loaded], ["MSFT"])


class ResolveModelFeatureFrameTests(unittest.TestCase):
    def setUp(self):
        self.requested = ["AAPL", "MSFT", "JPM"]
        self.snapshots = [
            dated_snapshot("AAPL", "Technology", today_iso()),
            dated_snapshot("MSFT", "Technology", today_iso()),
            dated_snapshot("JPM", "Financials", today_iso()),
        ]

    def _warm_store(self, db_path: Path, count: int = 60) -> None:
        store = SnapshotStore(str(db_path))
        for index, ticker in enumerate(peer_universe_for_market("US")[:count]):
            store.save_snapshot(dated_snapshot(ticker, SECTORS[index % len(SECTORS)], today_iso()))

    def test_cold_store_declines_to_score(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache.sqlite"
            SnapshotStore(str(db_path))

            resolution = resolve_model_feature_frame(
                snapshots=self.snapshots,
                tickers=self.requested,
                market="US",
                as_of_date=today_iso(),
                db_path=db_path,
                include_regime_features=False,
            )

        # No peers warmed and no US fallback panel, so the model is skipped
        # rather than scored on a third of its contract.
        self.assertIsNone(resolution.frame)
        self.assertIn("live_rejected", resolution.status)

    def test_warm_store_builds_live_features(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache.sqlite"
            self._warm_store(db_path)

            resolution = resolve_model_feature_frame(
                snapshots=self.snapshots,
                tickers=self.requested,
                market="US",
                as_of_date=today_iso(),
                db_path=db_path,
                include_regime_features=False,
            )

        self.assertEqual(resolution.source, "live")
        self.assertIsNotNone(resolution.frame)
        self.assertEqual(sorted(resolution.frame["ticker"].tolist()), sorted(self.requested))
        self.assertIn("coverage=", resolution.status)

    def test_live_features_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache.sqlite"
            self._warm_store(db_path)

            resolution = resolve_model_feature_frame(
                snapshots=self.snapshots,
                tickers=self.requested,
                market="US",
                as_of_date=today_iso(),
                db_path=db_path,
                use_live_features=False,
                include_regime_features=False,
            )

        self.assertNotEqual(resolution.source, "live")

    def test_explicit_panel_overrides_live_path(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache.sqlite"
            self._warm_store(db_path)

            panel_path = Path(tmpdir) / "panel.parquet"
            pd.DataFrame(
                {
                    "ticker": self.requested,
                    "rebalance_date": [pd.Timestamp("2026-03-31")] * len(self.requested),
                    "roe": [0.2, 0.3, 0.1],
                }
            ).to_parquet(panel_path)

            resolution = resolve_model_feature_frame(
                snapshots=self.snapshots,
                tickers=self.requested,
                market="US",
                as_of_date=today_iso(),
                db_path=db_path,
                explicit_panel=panel_path,
                include_regime_features=False,
            )

        self.assertEqual(resolution.source, "panel")
        self.assertEqual(resolution.panel_path, panel_path)

    def test_india_falls_back_to_prepared_panel_not_live(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache.sqlite"
            SnapshotStore(str(db_path))

            resolution = resolve_model_feature_frame(
                snapshots=[dated_snapshot("RELIANCE.NS", "Energy", today_iso())],
                tickers=["RELIANCE.NS"],
                market="INDIA",
                as_of_date=today_iso(),
                db_path=db_path,
                include_regime_features=False,
            )

        # India must never take the snapshot-derived live path; it either loads
        # its prepared price panel or reports that the panel is unavailable.
        self.assertNotEqual(resolution.source, "live")


if __name__ == "__main__":
    unittest.main()
