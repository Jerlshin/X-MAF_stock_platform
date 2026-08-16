"""Tests for the live LambdaMART feature path and its peer-universe dependency."""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from investment_research.analysis.fundamental.feature_contract import (
    MIN_LIVE_FEATURE_COVERAGE,
    LambdamartFeatureContract,
    LambdamartFeatureContractError,
    get_market_contract_config,
    load_lambdamart_feature_contract,
    normalize_contract_market,
)
from investment_research.analysis.fundamental.live_india_feature_builder import (
    build_live_india_model_frame,
)
from investment_research.analysis.fundamental.live_feature_builder import (
    build_live_model_frame,
)
from investment_research.analysis.fundamental.peer_universe import (
    DEFAULT_PEER_SNAPSHOT_MAX_AGE_DAYS,
    PeerUniverseUnsupported,
    load_cached_market_snapshots,
    load_cached_peer_snapshots,
    merge_snapshot_universe,
    peer_universe_for_market,
)
from investment_research.data.snapshots.store import SnapshotStore
from investment_research.research.datasets.india_bhavcopy_stores import compute_price_feature_snapshot
from investment_research.pipeline.assembly.model_features import (
    load_model_feature_frame,
    resolve_model_feature_frame,
)

from tests.test_live_lambdamart_feature_builder import make_snapshot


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


class IndiaLiveFeatureTests(unittest.TestCase):
    @staticmethod
    def _price_loader(ticker: str, _start: str, end: str) -> pd.DataFrame:
        decision = pd.Timestamp(end) - pd.Timedelta(days=1)
        index = pd.bdate_range(end=decision, periods=300)
        ticker_offset = sum(ord(character) for character in ticker) % 17
        close = pd.Series(
            [100.0 + ticker_offset + index_value * 0.25 for index_value in range(len(index))],
            index=index,
        )
        frame = pd.DataFrame(
            {
                "Close": close,
                "Adj Close": close,
                "Volume": 1_000_000 + ticker_offset * 100 + pd.Series(range(len(index)), index=index),
            },
            index=index,
        )
        frame.attrs["price_source"] = "fixture_price_repository"
        return frame

    @staticmethod
    def _reference_frame(as_of: str) -> pd.DataFrame:
        tickers = ["RELIANCE.NS", *[f"ENERGY{i}.NS" for i in range(8)]]
        return pd.DataFrame(
            {
                "rebalance_date": [pd.Timestamp(as_of)] * len(tickers),
                "ticker": tickers,
                "sector": ["Energy"] * len(tickers),
            }
        )

    def test_india_live_price_builder_satisfies_contract_and_lineage(self):
        as_of = today_iso()
        snapshot = dated_snapshot("RELIANCE.NS", "Energy", as_of)
        snapshot.market = "INDIA"

        result = build_live_india_model_frame(
            [snapshot],
            requested_tickers=["RELIANCE.NS"],
            as_of_date=as_of,
            reference_frame=self._reference_frame(as_of),
            price_history_loader=self._price_loader,
            peers_per_sector=5,
        )

        self.assertTrue(result.is_scorable())
        self.assertGreaterEqual(result.coverage.min_row_coverage, MIN_LIVE_FEATURE_COVERAGE)
        self.assertEqual(result.frame["ticker"].tolist(), ["RELIANCE.NS"])
        price_as_of = result.frame["price_as_of_date"].dt.date.astype(str).tolist()
        self.assertLessEqual(price_as_of[0], as_of)
        self.assertTrue(result.frame["avg_delivery_qty_3m"].isna().all())
        self.assertTrue(result.frame["avg_delivery_pct_3m"].isna().all())
        self.assertTrue(result.frame["price_momentum_1m_sector_percentile"].notna().all())
        self.assertEqual(result.frame.iloc[0]["price_source"], "fixture_price_repository")

    def test_india_live_price_builder_requires_explicit_loader(self):
        as_of = today_iso()
        snapshot = dated_snapshot("RELIANCE.NS", "Energy", as_of)
        snapshot.market = "INDIA"

        with self.assertRaisesRegex(ValueError, "repository-backed price_history_loader"):
            build_live_india_model_frame(
                [snapshot],
                requested_tickers=["RELIANCE.NS"],
                as_of_date=as_of,
                reference_frame=self._reference_frame(as_of),
            )

    def test_india_live_price_builder_rejects_stale_history(self):
        as_of = today_iso()
        snapshot = dated_snapshot("RELIANCE.NS", "Energy", as_of)
        snapshot.market = "INDIA"

        def stale_loader(ticker: str, start: str, end: str) -> pd.DataFrame:
            frame = self._price_loader(ticker, start, end)
            frame.index = frame.index - pd.Timedelta(days=30)
            return frame

        result = build_live_india_model_frame(
            [snapshot],
            requested_tickers=["RELIANCE.NS"],
            as_of_date=as_of,
            reference_frame=self._reference_frame(as_of),
            price_history_loader=stale_loader,
            peers_per_sector=5,
        )

        self.assertFalse(result.is_scorable())
        self.assertTrue(any("rejected stale price history" in item for item in result.diagnostics))

    def test_live_price_formula_keeps_training_200_day_minimum(self):
        index = pd.bdate_range(end=today_iso(), periods=150)
        rows = pd.DataFrame(
            {
                "date": index,
                "effective_close": [100.0 + position for position in range(len(index))],
                "volume": [1_000 + position for position in range(len(index))],
                "delivery_qty": [None] * 100 + list(range(50)),
                "delivery_pct": [None] * len(index),
                "adjustment_status": ["fixture"] * len(index),
            }
        )

        result = compute_price_feature_snapshot(rows, pd.Timestamp(today_iso()))

        self.assertTrue(pd.isna(result.features["price_to_200dma"]))
        self.assertEqual(result.features["avg_delivery_qty_3m"], 24.5)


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

    def test_deterministic_india_peers_load_from_warm_market_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache.sqlite"
            store = SnapshotStore(str(db_path))
            store.save_snapshot(dated_snapshot("RELIANCE.NS", "Energy", today_iso()))
            india_peer = dated_snapshot("TCS.NS", "Technology", today_iso())
            india_peer.market = "INDIA"
            requested = dated_snapshot("RELIANCE.NS", "Energy", today_iso())
            requested.market = "INDIA"
            store.save_snapshot(requested)
            store.save_snapshot(india_peer)
            store.save_snapshot(dated_snapshot("AAPL", "Technology", today_iso()))

            loaded = load_cached_market_snapshots(
                market="INDIA",
                db_path=db_path,
                exclude_tickers=["RELIANCE.NS"],
            )

        self.assertEqual([snapshot.ticker for snapshot in loaded], ["TCS.NS"])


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

    def test_panel_loader_selects_latest_row_not_after_decision_date(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            panel_path = Path(tmpdir) / "dated_panel.parquet"
            pd.DataFrame(
                {
                    "ticker": ["RELIANCE.NS", "RELIANCE.NS"],
                    "rebalance_date": [pd.Timestamp("2025-03-31"), pd.Timestamp("2026-03-31")],
                    "price_as_of_date": [pd.Timestamp("2025-03-31"), pd.Timestamp("2026-03-31")],
                    "price_momentum_1m": [0.05, 0.10],
                }
            ).to_parquet(panel_path)

            frame = load_model_feature_frame(
                panel_path,
                ["RELIANCE.NS"],
                as_of_date="2025-12-31",
            )

        self.assertEqual(frame["rebalance_date"].dt.date.astype(str).tolist(), ["2025-03-31"])
        self.assertEqual(frame["price_momentum_1m"].tolist(), [0.05])

    def test_us_artifact_quarantine_blocks_cold_store_scoring(self):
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

        self.assertIsNone(resolution.frame)
        self.assertIn("artifact_quarantined", resolution.status)
        self.assertIsNotNone(resolution.safety)
        self.assertFalse(resolution.safety.allowed)

    def test_us_artifact_quarantine_blocks_even_with_warm_peers(self):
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

        self.assertEqual(resolution.source, "none")
        self.assertIsNone(resolution.frame)
        self.assertIn("artifact_quarantined", resolution.status)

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
            SnapshotStore(str(db_path))

            panel_path = Path(tmpdir) / "panel.parquet"
            pd.DataFrame(
                {
                    "ticker": ["RELIANCE.NS"],
                    "rebalance_date": [pd.Timestamp(today_iso())],
                    "price_as_of_date": [pd.Timestamp(today_iso())],
                    "price_momentum_1m": [0.05],
                }
            ).to_parquet(panel_path)

            resolution = resolve_model_feature_frame(
                snapshots=[dated_snapshot("RELIANCE.NS", "Energy", today_iso())],
                tickers=["RELIANCE.NS"],
                market="INDIA",
                as_of_date=today_iso(),
                db_path=db_path,
                explicit_panel=panel_path,
                include_regime_features=False,
            )

        self.assertEqual(resolution.source, "panel")
        self.assertEqual(resolution.panel_path, panel_path)
        self.assertTrue(resolution.safety.allowed)

    def test_india_falls_back_to_prepared_panel_not_live(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache.sqlite"
            SnapshotStore(str(db_path))
            panel_path = Path(tmpdir) / "stale_india_panel.parquet"
            pd.DataFrame(
                {
                    "ticker": ["RELIANCE.NS"],
                    "rebalance_date": [pd.Timestamp("2020-03-31")],
                    "price_as_of_date": [pd.Timestamp("2020-03-31")],
                    "price_momentum_1m": [0.05],
                }
            ).to_parquet(panel_path)

            with patch(
                "investment_research.pipeline.assembly.model_features.default_model_feature_panel_for_market",
                return_value=panel_path,
            ), patch(
                "investment_research.pipeline.assembly.model_features.build_live_india_model_frame",
                side_effect=RuntimeError("price provider offline"),
            ):
                resolution = resolve_model_feature_frame(
                    snapshots=[dated_snapshot("RELIANCE.NS", "Energy", today_iso())],
                    tickers=["RELIANCE.NS"],
                    market="INDIA",
                    as_of_date=today_iso(),
                    db_path=db_path,
                    include_regime_features=False,
                )

        self.assertEqual(resolution.source, "none")
        self.assertIsNone(resolution.frame)
        self.assertIn("stale_model_panel", resolution.status)

    def test_india_prefers_safe_live_price_features(self):
        as_of = today_iso()
        snapshot = dated_snapshot("RELIANCE.NS", "Energy", as_of)
        snapshot.market = "INDIA"
        live = build_live_india_model_frame(
            [snapshot],
            requested_tickers=["RELIANCE.NS"],
            as_of_date=as_of,
            reference_frame=IndiaLiveFeatureTests._reference_frame(as_of),
            price_history_loader=IndiaLiveFeatureTests._price_loader,
            peers_per_sector=5,
        )

        with tempfile.TemporaryDirectory() as tmpdir, patch(
            "investment_research.pipeline.assembly.model_features.build_live_india_model_frame",
            return_value=live,
        ) as mocked_builder:
            resolution = resolve_model_feature_frame(
                snapshots=[snapshot],
                tickers=["RELIANCE.NS"],
                market="INDIA",
                as_of_date=as_of,
                db_path=Path(tmpdir) / "cache.sqlite",
                include_regime_features=False,
            )

        self.assertEqual(resolution.source, "live")
        self.assertIsNotNone(resolution.frame)
        self.assertTrue(resolution.safety.allowed)
        self.assertTrue(callable(mocked_builder.call_args.kwargs["price_history_loader"]))


if __name__ == "__main__":
    unittest.main()
