"""Phase 6 common-core, market-extension, and promotion-gate tests."""

from __future__ import annotations

import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from investment_research.agents.fundamental.lambdamart_feature_contract import (
    LambdamartFeatureContract,
)
from investment_research.agents.fundamental.model_scorer import _load_bundle
from investment_research.data.ownership.model_features import (
    COMMON_OWNERSHIP_MODEL_FEATURES,
    INDIA_OWNERSHIP_MODEL_FEATURES,
    US_OWNERSHIP_MODEL_FEATURES,
)
from investment_research.models.fundamental.ownership_promotion import (
    OWNERSHIP_PROMOTION_FILENAME,
    OwnershipPromotionError,
    OwnershipPromotionThresholds,
    evaluate_ownership_promotion,
    load_ownership_promotion_evidence,
    ownership_feature_columns_for_market,
)
from investment_research.models.fundamental.phase_feature_contracts import (
    PHASE6_COMMON_FACTOR_FAMILIES,
    phase6_market_contract,
    phase_feature_columns,
)
from investment_research.models.fundamental.prepare_phase_panel import (
    PhasePanelError,
    prepare_phase_training_panel,
)
from investment_research.models.fundamental.train_lambdamart_final import (
    run_final_training,
)


def walk_forward_summary(*, rank_ic: float, ndcg10: float, folds: int = 5) -> dict:
    return {
        "fold_count": folds,
        "query_count": 20,
        "fold_config": {
            "min_train_queries": 8,
            "val_queries": 2,
            "test_queries": 2,
            "step_queries": 2,
            "purge_queries": 1,
            "max_folds": None,
        },
        "training_config": {
            "label_col": "label_12m_excess",
            "query_col": "query_id",
            "relevance_bins": 5,
        },
        "preprocessing": {"mode": "robust_zscore", "clip_value": 5.0},
        "average_oos_metrics": {"rank_ic": rank_ic, "ndcg@10": ndcg10},
        "fold_stability": {"rank_ic": {"positive_fold_rate": 0.60}},
    }


def ownership_history_panel(market: str = "US") -> pd.DataFrame:
    dates = pd.date_range("2022-03-31", periods=13, freq="QE")
    rows = []
    for index, rebalance in enumerate(dates):
        row = {
            "rebalance_date": rebalance,
            "query_id": rebalance.strftime("%Y%m%d"),
            "ticker": f"T{index:02d}",
            "ownership_available_at": rebalance - pd.Timedelta(days=1),
            "ownership_evidence_available": 1.0,
        }
        row.update(
            {
                feature: float(index + 1)
                for feature in ownership_feature_columns_for_market(market)
            }
        )
        rows.append(row)
    return pd.DataFrame(rows)


def phase6_panel(market: str, *, include_ownership: bool) -> pd.DataFrame:
    row = {
        feature: 1.0
        for feature in phase_feature_columns(
            6,
            market,
            include_ownership=include_ownership,
        )
    }
    row.update(
        {
            "rebalance_date": pd.Timestamp("2025-04-30"),
            "ticker": "AAA.NS" if market == "INDIA" else "AAA",
            "market": market,
            "sector": "Technology",
            "query_id": "20250430",
            "query_id_mkt": f"20250430_{market}",
            "query_id_sector": f"20250430_{market}_Technology",
            "price_feature_as_of_date": pd.Timestamp("2025-04-30"),
            "price_as_of_date": pd.Timestamp("2025-04-30"),
            "fundamental_period_end": pd.Timestamp("2024-12-31"),
            "fundamental_available_at": pd.Timestamp("2025-02-15"),
            "label_12m_excess": 0.10,
            "unexpected_numeric": 99.0,
        }
    )
    if market == "INDIA":
        row.update(
            {
                "membership_available_at": pd.Timestamp("2025-01-01"),
                "sector_available_at": pd.Timestamp("2025-01-01"),
            }
        )
    if include_ownership:
        row.update(
            {
                "ownership_available_at": pd.Timestamp("2025-04-20"),
                "ownership_snapshot_as_of_date": pd.Timestamp("2025-03-31"),
                "ownership_evidence_available": 1.0,
            }
        )
    return pd.DataFrame([row])


def passing_evidence(market: str = "US") -> dict:
    return evaluate_ownership_promotion(
        ownership_history_panel(market),
        market=market,
        baseline_summary=walk_forward_summary(rank_ic=0.04, ndcg10=0.40),
        candidate_summary=walk_forward_summary(rank_ic=0.06, ndcg10=0.42),
    )


class Phase6FactorContractTests(unittest.TestCase):
    def test_common_family_names_match_while_market_extensions_remain_distinct(self):
        us = phase6_market_contract("US", include_ownership=True)
        india = phase6_market_contract("INDIA", include_ownership=True)

        self.assertEqual(
            set(us.common_factor_families),
            set(india.common_factor_families),
        )
        self.assertEqual(
            set(PHASE6_COMMON_FACTOR_FAMILIES),
            set(us.common_factor_families) - {"peer_relative", "institutional_ownership"},
        )
        self.assertIn("delivery_liquidity", india.market_extension_families)
        self.assertIn("promoter_ownership", india.market_extension_families)
        self.assertIn("market_regime", us.market_extension_families)
        self.assertIn("insider_activity", us.market_extension_families)
        self.assertIn("institutional_13f_flow", us.market_extension_families)
        self.assertNotEqual(us.feature_columns, india.feature_columns)

    def test_default_common_core_excludes_ownership_until_evidence_exists(self):
        for market in ("US", "INDIA"):
            columns = phase_feature_columns(6, market)
            self.assertFalse(any(column.startswith("ownership_") for column in columns))

    def test_market_specific_ownership_does_not_leak_across_contracts(self):
        us = set(phase_feature_columns(6, "US", include_ownership=True))
        india = set(phase_feature_columns(6, "INDIA", include_ownership=True))

        self.assertTrue(set(COMMON_OWNERSHIP_MODEL_FEATURES).issubset(us & india))
        self.assertTrue(set(US_OWNERSHIP_MODEL_FEATURES).issubset(us))
        self.assertFalse(set(US_OWNERSHIP_MODEL_FEATURES) & india)
        self.assertTrue(set(INDIA_OWNERSHIP_MODEL_FEATURES).issubset(india))
        self.assertFalse(set(INDIA_OWNERSHIP_MODEL_FEATURES) & us)


class OwnershipPromotionGateTests(unittest.TestCase):
    def test_gate_passes_only_with_pit_history_and_comparable_improvement(self):
        report = passing_evidence("US")

        self.assertTrue(report["passed"])
        self.assertGreaterEqual(report["panel_evidence"]["history_years"], 3.0)
        self.assertTrue(all(check["passed"] for check in report["checks"].values()))

    def test_gate_detects_lineage_lookahead_config_mismatch_and_metric_regression(self):
        panel = ownership_history_panel("US")
        panel.loc[0, "ownership_available_at"] = panel.loc[0, "rebalance_date"] + pd.Timedelta(days=1)
        baseline = walk_forward_summary(rank_ic=0.05, ndcg10=0.42)
        candidate = walk_forward_summary(rank_ic=0.04, ndcg10=0.40, folds=4)
        candidate["fold_config"]["test_queries"] = 3

        report = evaluate_ownership_promotion(
            panel,
            market="US",
            baseline_summary=baseline,
            candidate_summary=candidate,
        )

        self.assertFalse(report["passed"])
        for check in (
            "pit_lineage",
            "comparable_walk_forward",
            "walk_forward_folds",
            "rank_ic_delta",
            "ndcg_at_10_delta",
        ):
            self.assertFalse(report["checks"][check]["passed"])

    def test_gate_rejects_wrong_market_extension_columns(self):
        panel = ownership_history_panel("US")
        panel[INDIA_OWNERSHIP_MODEL_FEATURES[0]] = 1.0
        report = evaluate_ownership_promotion(
            panel,
            market="US",
            baseline_summary=walk_forward_summary(rank_ic=0.04, ndcg10=0.40),
            candidate_summary=walk_forward_summary(rank_ic=0.06, ndcg10=0.42),
        )
        self.assertFalse(report["checks"]["market_ownership_contract"]["passed"])

    def test_loader_rejects_failed_inconsistent_and_wrong_market_evidence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "evidence.json"
            failed = passing_evidence("US")
            failed["passed"] = False
            path.write_text(json.dumps(failed), encoding="utf-8")
            with self.assertRaisesRegex(OwnershipPromotionError, "did not pass"):
                load_ownership_promotion_evidence(path)

            inconsistent = passing_evidence("US")
            inconsistent["checks"]["rank_ic_delta"]["passed"] = False
            path.write_text(json.dumps(inconsistent), encoding="utf-8")
            with self.assertRaisesRegex(OwnershipPromotionError, "inconsistent"):
                load_ownership_promotion_evidence(path)

            path.write_text(json.dumps(passing_evidence("US")), encoding="utf-8")
            with self.assertRaisesRegex(OwnershipPromotionError, "does not match"):
                load_ownership_promotion_evidence(path, expected_market="INDIA")

    def test_threshold_validation_rejects_invalid_coverage(self):
        with self.assertRaisesRegex(ValueError, "between 0 and 1"):
            OwnershipPromotionThresholds(minimum_evidence_coverage=1.1).validate()
        with self.assertRaisesRegex(ValueError, "non-negative"):
            OwnershipPromotionThresholds(minimum_rank_ic_delta=-0.01).validate()


class Phase6PreparationAndArtifactTests(unittest.TestCase):
    def test_preparer_defaults_to_non_ownership_common_core(self):
        prepared, report = prepare_phase_training_panel(
            phase6_panel("US", include_ownership=False),
            phase=6,
            market="US",
        )
        self.assertEqual(report["ownership_mode"], "exclude")
        self.assertFalse(report["phase6_factor_contract"]["ownership_included"])
        self.assertNotIn("unexpected_numeric", prepared.columns)
        self.assertFalse(any(column.startswith("ownership_") for column in prepared.columns))

    def test_candidate_preserves_only_market_appropriate_ownership(self):
        prepared, report = prepare_phase_training_panel(
            phase6_panel("INDIA", include_ownership=True),
            phase=6,
            market="INDIA",
            ownership_mode="candidate",
        )
        self.assertFalse(report["promotion"]["ownership_promotion_gate_passed"])
        self.assertIn("ownership_promoter_pct", prepared.columns)
        self.assertNotIn("ownership_insider_net_buy_90d", prepared.columns)

    def test_promoted_mode_requires_matching_passed_evidence(self):
        frame = phase6_panel("US", include_ownership=True)
        with self.assertRaisesRegex(PhasePanelError, "requires passed"):
            prepare_phase_training_panel(
                frame,
                phase=6,
                market="US",
                ownership_mode="promoted",
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            evidence_path = Path(tmpdir) / "evidence.json"
            evidence_path.write_text(json.dumps(passing_evidence("US")), encoding="utf-8")
            prepared, report = prepare_phase_training_panel(
                frame,
                phase=6,
                market="US",
                ownership_mode="promoted",
                ownership_promotion_evidence=evidence_path,
            )
            self.assertIn("ownership_13f_value_change_qoq", prepared.columns)
            self.assertTrue(report["promotion"]["ownership_promotion_gate_passed"])

            evidence_path.write_text(json.dumps(passing_evidence("INDIA")), encoding="utf-8")
            with self.assertRaisesRegex(PhasePanelError, "does not match"):
                prepare_phase_training_panel(
                    frame,
                    phase=6,
                    market="US",
                    ownership_mode="promoted",
                    ownership_promotion_evidence=evidence_path,
                )

    def test_runtime_contract_fails_closed_without_artifact_evidence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            artifact = Path(tmpdir)
            features = ["market_cap", "ownership_institutional_pct"]
            model_path = artifact / "model.json"
            model_path.write_text("{}", encoding="utf-8")
            (artifact / "final_model_manifest.json").write_text(
                json.dumps(
                    {
                        "canonical_model_path": str(model_path),
                        "query_col": "query_id",
                        "date_col": "rebalance_date",
                    }
                ),
                encoding="utf-8",
            )
            (artifact / "feature_columns.json").write_text(
                json.dumps(features), encoding="utf-8"
            )
            with self.assertRaises(FileNotFoundError):
                LambdamartFeatureContract.from_artifact_dir(
                    artifact,
                    expected_feature_count=2,
                    expected_market="US",
                )
            with self.assertRaises(FileNotFoundError):
                _load_bundle(artifact, "test", expected_market="US")

            (artifact / OWNERSHIP_PROMOTION_FILENAME).write_text(
                json.dumps(passing_evidence("US")), encoding="utf-8"
            )
            contract = LambdamartFeatureContract.from_artifact_dir(
                artifact,
                expected_feature_count=2,
                expected_market="US",
            )
            self.assertEqual(contract.feature_columns, tuple(features))
            self.assertEqual(
                _load_bundle(artifact, "test", expected_market="US").feature_cols,
                features,
            )

    def test_final_trainer_blocks_ownership_before_model_fit_without_evidence(self):
        frame = pd.DataFrame(
            {
                "query_id": ["Q1"],
                "label_12m_excess": [0.1],
                "ownership_institutional_pct": [10.0],
            }
        )
        args = argparse.Namespace(
            data="unused.parquet",
            label_col="label_12m_excess",
            query_col="query_id",
            date_col="rebalance_date",
            cross_sectional_preprocess="none",
            preprocess_clip=5.0,
            max_feature_missing_pct=50.0,
            exclude_features="",
            ownership_promotion_evidence="",
            market="US",
        )
        with patch(
            "investment_research.models.fundamental.train_lambdamart_final._load_final_dataset",
            return_value=frame,
        ), patch(
            "investment_research.models.fundamental.train_lambdamart_final.infer_feature_columns",
            return_value=["ownership_institutional_pct"],
        ), patch(
            "investment_research.models.fundamental.train_lambdamart_final._select_feature_columns",
            return_value=(["ownership_institutional_pct"], {}),
        ):
            with self.assertRaisesRegex(OwnershipPromotionError, "no passed"):
                run_final_training(args)

    def test_final_trainer_embeds_passed_evidence_in_artifact(self):
        class FakeModel:
            def save_model(self, path):
                Path(path).write_text("{}", encoding="utf-8")

        frame = pd.DataFrame(
            {
                "query_id": ["Q1"],
                "label_12m_excess": [0.1],
                "ownership_institutional_pct": [10.0],
            }
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            evidence_path = root / "passed.json"
            evidence_path.write_text(json.dumps(passing_evidence("US")), encoding="utf-8")
            output_dir = root / "artifact"
            args = argparse.Namespace(
                data="unused.parquet",
                label_col="label_12m_excess",
                query_col="query_id",
                date_col="rebalance_date",
                cross_sectional_preprocess="none",
                preprocess_clip=5.0,
                max_feature_missing_pct=50.0,
                exclude_features="",
                ownership_promotion_evidence=str(evidence_path),
                market="US",
                relevance_bins=5,
                num_boost_round=5,
                verbose_eval=0,
                output_dir=str(output_dir),
                model_version="phase6-test",
                save_predictions=False,
                walk_forward_summary=str(root / "missing-summary.json"),
            )
            metrics = {
                "features": ["ownership_institutional_pct"],
                "feature_count": 1,
                "feature_drop_summary": {},
                "model_params": {},
            }
            with patch(
                "investment_research.models.fundamental.train_lambdamart_final._load_final_dataset",
                return_value=frame,
            ), patch(
                "investment_research.models.fundamental.train_lambdamart_final.infer_feature_columns",
                return_value=["ownership_institutional_pct"],
            ), patch(
                "investment_research.models.fundamental.train_lambdamart_final._select_feature_columns",
                return_value=(["ownership_institutional_pct"], {}),
            ), patch(
                "investment_research.models.fundamental.train_lambdamart_final.build_xgb_params",
                return_value={},
            ), patch(
                "investment_research.models.fundamental.train_lambdamart_final.train_final_model",
                return_value=(FakeModel(), metrics, pd.DataFrame()),
            ):
                manifest = run_final_training(args)

            embedded = output_dir / OWNERSHIP_PROMOTION_FILENAME
            self.assertTrue(embedded.exists())
            self.assertEqual(
                Path(manifest["ownership_promotion_evidence_path"]),
                embedded.resolve(),
            )
            self.assertTrue(
                load_ownership_promotion_evidence(
                    embedded, expected_market="US"
                )["passed"]
            )


if __name__ == "__main__":
    unittest.main()
