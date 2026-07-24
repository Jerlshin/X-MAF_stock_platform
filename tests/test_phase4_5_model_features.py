"""Edge-case coverage for cross-market parity and ownership model features."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from investment_research.agents.fundamental.lambdamart_feature_contract import (
    LambdamartFeatureContract,
)
from investment_research.agents.fundamental.live_lambdamart_feature_builder import (
    build_live_lambdamart_feature_frame,
    build_live_model_frame,
)
from investment_research.agents.fundamental.live_india_feature_builder import (
    build_live_india_model_frame,
)
from investment_research.data.fundamental.datasetBuilder import (
    PriceLoader,
    build_pit_fundamental_features,
)
from investment_research.data.fundamental.india_bhavcopy_stores import (
    compute_price_feature_snapshot,
    normalize_external_price_history,
)
from investment_research.data.fundamental.pit_fundamentals import PITFundamentalStore
from investment_research.data.model_integrity import (
    ModelSafetyPolicy,
    assess_runtime_model_frame,
)
from investment_research.data.ownership.model_features import build_ownership_model_features
from investment_research.data.ownership.schemas import (
    DealEvent,
    InsiderTransaction,
    InstitutionalHolding,
    OwnershipSnapshot,
)
from investment_research.data.ownership.store import OwnershipStore
from investment_research.models.fundamental.phase_feature_contracts import (
    OWNERSHIP_MODEL_FEATURES,
    SHARED_PRICE_FEATURES,
    US_REGIME_FEATURES,
    phase_feature_columns,
    validate_phase_panel,
)
from investment_research.models.fundamental.prepare_phase_panel import (
    PhasePanelError,
    prepare_phase_training_panel,
)
from tests.test_live_lambdamart_feature_builder import make_snapshot


def price_history(*, periods: int = 320, end: str = "2026-05-04") -> pd.DataFrame:
    index = pd.bdate_range(end=end, periods=periods)
    values = pd.Series(np.linspace(100.0, 180.0, periods), index=index)
    return pd.DataFrame(
        {
            "Adj Close": values,
            "Close": values * 0.5,
            "Volume": np.linspace(1_000.0, 3_000.0, periods),
        },
        index=index,
    )


def complete_phase_panel(phase: int, market: str) -> pd.DataFrame:
    row = {feature: 1.0 for feature in phase_feature_columns(phase, market)}
    row.update(
        {
            "rebalance_date": pd.Timestamp("2025-04-30"),
            "ticker": "AAA.NS" if market in {"IN", "INDIA"} else "AAA",
            "market": market,
            "sector": "Technology",
            "query_id": "20250430",
            "query_id_mkt": f"20250430_{market}",
            "query_id_sector": f"20250430_{market}_Technology",
            "price_feature_as_of_date": pd.Timestamp("2025-04-30"),
            "price_as_of_date": pd.Timestamp("2025-04-30"),
            "fundamental_period_end": pd.Timestamp("2024-12-31"),
            "fundamental_available_at": pd.Timestamp("2025-02-15"),
            "label_12m_excess": 0.15,
            "unexpected_numeric": 999.0,
        }
    )
    if market in {"IN", "INDIA"}:
        row.update(
            {
                "membership_available_at": pd.Timestamp("2025-01-01"),
                "sector_available_at": pd.Timestamp("2025-01-01"),
            }
        )
    if phase == 5:
        row.update(
            {
                "ownership_available_at": pd.Timestamp("2025-04-20"),
                "ownership_evidence_available": 1.0,
            }
        )
    return pd.DataFrame([row])


class PITFundamentalStoreTests(unittest.TestCase):
    def test_selects_latest_filing_available_not_latest_period(self):
        store = PITFundamentalStore(
            frame=pd.DataFrame(
                [
                    {
                        "symbol": "AAA",
                        "period_end": "2024-12-31",
                        "filing_date": "2025-02-10",
                        "market_cap": 100,
                        "roe": 0.10,
                    },
                    {
                        "symbol": "AAA",
                        "period_end": "2025-03-31",
                        "filing_date": "2025-05-20",
                        "market_cap": 120,
                        "roe": 0.12,
                    },
                ]
            )
        )
        record = store.latest_record("AAA.NS", "2025-04-30")
        self.assertEqual(record["market_cap"], 100)
        self.assertEqual(record["fundamental_available_at"], pd.Timestamp("2025-02-10"))

    def test_rejects_missing_availability_and_impossible_filing_date(self):
        with self.assertRaisesRegex(ValueError, "fundamental_available_at"):
            PITFundamentalStore(
                frame=pd.DataFrame([{"ticker": "AAA", "period_end": "2024-12-31"}])
            )
        with self.assertRaisesRegex(ValueError, "cannot precede"):
            PITFundamentalStore(
                frame=pd.DataFrame(
                    [
                        {
                            "ticker": "AAA",
                            "period_end": "2024-12-31",
                            "filing_date": "2024-12-01",
                        }
                    ]
                )
            )

    def test_preserves_precomputed_canonical_factor_values(self):
        features = build_pit_fundamental_features(
            {
                "revenue_accel": 0.25,
                "alpha_quality_growth": 0.75,
            }
        )
        self.assertEqual(features["revenue_accel"], 0.25)
        self.assertEqual(features["alpha_quality_growth"], 0.75)


class SharedPriceFeatureTests(unittest.TestCase):
    def test_normalizer_prefers_adjusted_close_and_snapshot_excludes_future(self):
        raw = price_history(periods=300, end="2026-05-05")
        normalized = normalize_external_price_history(raw)
        snapshot = compute_price_feature_snapshot(normalized, pd.Timestamp("2026-05-04"))
        expected = float(raw.loc[:"2026-05-04", "Adj Close"].iloc[-1])
        self.assertEqual(snapshot.as_of_date, pd.Timestamp("2026-05-04"))
        self.assertAlmostEqual(snapshot.features["price_close"], expected)
        self.assertNotAlmostEqual(snapshot.features["price_close"], float(raw["Close"].iloc[-1]))
        self.assertGreater(snapshot.features["avg_volume_3m"], 0)

    def test_normalizer_accepts_date_column_and_rejects_multi_ticker_frame(self):
        raw = price_history(periods=10).reset_index(names="date")
        normalized = normalize_external_price_history(raw)
        self.assertEqual(len(normalized), 10)
        multi = price_history(periods=10)
        multi.columns = pd.MultiIndex.from_tuples(
            [("Adj Close", "AAA"), ("Adj Close", "BBB"), ("Volume", "AAA")]
        )
        with self.assertRaisesRegex(ValueError, "exactly one ticker"):
            normalize_external_price_history(multi)

    def test_historical_loader_buffers_start_and_uses_volume_without_future_rows(self):
        loader = PriceLoader(["AAA"], {"Unknown": "SPY"}, "2025-01-01", "2025-12-31")
        self.assertLess(pd.Timestamp(loader.history_start), pd.Timestamp(loader.start))
        history = price_history(periods=300, end="2026-05-05")
        loader._price_cache = pd.DataFrame({"AAA": history["Adj Close"]})
        loader._volume_cache = pd.DataFrame({"AAA": history["Volume"]})
        snapshot = loader.get_trailing_feature_snapshot("AAA", pd.Timestamp("2026-05-04"))
        self.assertEqual(snapshot.as_of_date, pd.Timestamp("2026-05-04"))
        self.assertGreater(snapshot.features["avg_volume_3m"], 0)


class OwnershipModelFeatureTests(unittest.TestCase):
    def test_features_are_filing_gated_and_13f_amendment_is_not_double_counted(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = OwnershipStore(Path(tmpdir) / "ownership.sqlite")
            store.save_many(
                [
                    OwnershipSnapshot("AAA", "US", "2024-12-31", "2025-01-20", institutional_pct=20),
                    OwnershipSnapshot("AAA", "US", "2025-03-31", "2025-04-20", institutional_pct=24),
                    OwnershipSnapshot("AAA", "US", "2025-06-30", "2025-07-20", institutional_pct=30),
                    DealEvent("buy", "AAA", "2025-04-15", "Fund", "BUY", 100, 10, "BULK"),
                    DealEvent("future", "AAA", "2025-05-01", "Fund", "SELL", 500, 10, "BULK"),
                    InsiderTransaction("p", "AAA", "2025-04-10", "2025-04-11", "Jane", "Director", "P", 50, "A"),
                    InstitutionalHolding("prev", "AAA", "2024-12-31", "2025-02-14", "M", "1", "CUSIP", 100, 1_000),
                    InstitutionalHolding("current", "AAA", "2025-03-31", "2025-04-15", "M", "1", "CUSIP", 130, 1_300),
                    InstitutionalHolding("amendment", "AAA", "2025-03-31", "2025-04-25", "M", "1", "CUSIP", 140, 1_400),
                    InstitutionalHolding("future13f", "AAA", "2025-06-30", "2025-07-15", "M", "1", "CUSIP", 1_000, 10_000),
                ]
            )
            features = build_ownership_model_features(store, "AAA", "2025-04-30")

        self.assertEqual(features["ownership_institutional_change_qoq"], 4)
        self.assertEqual(features["ownership_net_bulk_deal_flow_30d"], 100)
        self.assertEqual(features["ownership_insider_net_buy_90d"], 50)
        self.assertEqual(features["ownership_13f_shares_change_qoq"], 40)
        self.assertEqual(features["ownership_13f_value_change_qoq"], 400)
        self.assertLessEqual(features["ownership_available_at"], "2025-04-30")

    def test_missing_evidence_is_explicit_not_fabricated_zero_flows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = OwnershipStore(Path(tmpdir) / "ownership.sqlite")
            features = build_ownership_model_features(store, "MISSING", "2025-04-30")
        self.assertEqual(features["ownership_evidence_available"], 0.0)
        self.assertIsNone(features["ownership_net_bulk_deal_flow_30d"])
        self.assertIsNone(features["ownership_insider_net_buy_90d"])


class PhaseContractTests(unittest.TestCase):
    def test_phase4_is_cross_market_union_and_retains_us_regime(self):
        us = set(phase_feature_columns(4, "US"))
        india = set(phase_feature_columns(4, "INDIA"))
        self.assertTrue(set(SHARED_PRICE_FEATURES).issubset(us))
        self.assertTrue(set(SHARED_PRICE_FEATURES).issubset(india))
        self.assertTrue(set(US_REGIME_FEATURES).issubset(us))
        self.assertFalse(set(US_REGIME_FEATURES) & india)
        self.assertIn("roe", india)
        self.assertIn("avg_delivery_pct_3m", india)

    def test_phase5_adds_ownership_without_mutating_phase4(self):
        phase4 = set(phase_feature_columns(4, "US"))
        phase5 = set(phase_feature_columns(5, "US"))
        self.assertEqual(phase5 - phase4, set(OWNERSHIP_MODEL_FEATURES))

    def test_validation_detects_lookahead_zero_ownership_and_duplicates(self):
        frame = complete_phase_panel(5, "US")
        frame.loc[0, "price_feature_as_of_date"] = pd.Timestamp("2025-05-01")
        frame.loc[0, "ownership_evidence_available"] = 0.0
        frame = pd.concat([frame, frame], ignore_index=True)
        validation = validate_phase_panel(frame, phase=5, market="US")
        self.assertFalse(validation.ok)
        self.assertEqual(validation.lookahead_rows["price_feature_as_of_date"], 2)
        self.assertEqual(validation.duplicate_query_ticker_rows, 1)
        self.assertTrue(any("zero point-in-time ownership" in error for error in validation.errors))

    def test_preparer_narrows_numeric_columns_to_explicit_contract(self):
        frame = complete_phase_panel(4, "INDIA")
        prepared, report = prepare_phase_training_panel(frame, phase=4, market="INDIA")
        self.assertNotIn("unexpected_numeric", prepared.columns)
        self.assertEqual(
            report["selected_feature_count"],
            len(phase_feature_columns(4, "INDIA")),
        )
        self.assertFalse(report["promotion"]["production_artifacts_modified"])

    def test_preparer_rejects_phase5_without_real_evidence(self):
        frame = complete_phase_panel(5, "US")
        frame["ownership_evidence_available"] = 0.0
        frame["ownership_available_at"] = pd.NaT
        with self.assertRaisesRegex(PhasePanelError, "ownership"):
            prepare_phase_training_panel(frame, phase=5, market="US")

    def test_runtime_audit_rejects_ownership_empty_explicit_panel(self):
        frame = complete_phase_panel(5, "US")
        frame["ownership_evidence_available"] = 0.0
        frame["ownership_available_at"] = pd.NaT
        policy = ModelSafetyPolicy(
            market="US",
            artifact_status="approved",
            max_panel_age_days=365,
            reason_codes=(),
            required_runtime_lineage_columns=("price_feature_as_of_date",),
            required_training_lineage_columns=(),
        )
        safety = assess_runtime_model_frame(
            frame,
            market="US",
            decision_date="2025-04-30",
            policy=policy,
        )
        self.assertFalse(safety.allowed)
        self.assertIn("missing_runtime_ownership_evidence", safety.finding_codes)


class LivePhaseFeatureTests(unittest.TestCase):
    def test_us_live_builder_uses_shared_price_engine(self):
        contract = LambdamartFeatureContract.from_feature_columns(
            ["market_cap", "price_momentum_1m", "avg_volume_3m"],
            expected_feature_count=3,
        )
        history = price_history()
        frame = build_live_lambdamart_feature_frame(
            [make_snapshot("AAA")],
            as_of_date="2026-05-04",
            feature_contract=contract,
            price_history_by_ticker={"AAA": history},
        )
        expected = compute_price_feature_snapshot(
            normalize_external_price_history(history),
            pd.Timestamp("2026-05-04"),
        )
        self.assertAlmostEqual(frame.loc[0, "price_momentum_1m"], expected.features["price_momentum_1m"])
        self.assertEqual(frame.loc[0, "price_feature_as_of_date"], pd.Timestamp("2026-05-04"))

    def test_phase5_live_contract_fails_closed_without_store(self):
        snapshots = [make_snapshot(f"A{index}") for index in range(8)]
        contract = LambdamartFeatureContract.from_feature_columns(
            ["market_cap", "ownership_evidence_available"],
            expected_feature_count=2,
        )
        result = build_live_model_frame(
            snapshots,
            requested_tickers=["A0"],
            as_of_date="2026-05-04",
            feature_contract=contract,
        )
        self.assertFalse(result.is_scorable())
        self.assertTrue(any("ownership store" in item for item in result.blocking_reasons))

    def test_india_live_phase4_combines_price_and_fundamental_peers(self):
        tickers = ["AAA.NS", *[f"P{index}.NS" for index in range(5)]]
        snapshots = [make_snapshot(ticker, sector="Energy") for ticker in tickers]
        for snapshot in snapshots:
            snapshot.market = "INDIA"
        reference = pd.DataFrame(
            {
                "ticker": tickers,
                "sector": ["Energy"] * len(tickers),
                "rebalance_date": [pd.Timestamp("2026-05-04")] * len(tickers),
            }
        )
        contract = LambdamartFeatureContract.from_feature_columns(
            ["price_momentum_1m", "roe", "roe_sector_percentile"],
            expected_feature_count=3,
        )

        def loader(_ticker: str, _start: str, end: str) -> pd.DataFrame:
            return price_history(end=str((pd.Timestamp(end) - pd.Timedelta(days=1)).date()))

        result = build_live_india_model_frame(
            snapshots,
            requested_tickers=["AAA.NS"],
            as_of_date="2026-05-04",
            feature_contract=contract,
            reference_frame=reference,
            price_history_loader=loader,
            peers_per_sector=5,
        )
        self.assertTrue(result.is_scorable())
        self.assertEqual(result.frame.loc[0, "roe"], 150.0 / 500.0)
        self.assertTrue(pd.notna(result.frame.loc[0, "roe_sector_percentile"]))


if __name__ == "__main__":
    unittest.main()
