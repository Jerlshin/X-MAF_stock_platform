import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from investment_research.analysis.fundamental.model_scorer import (
    ModelScoringService,
    get_market_model_config,
    normalize_model_market,
)


def _write_bundle(root: Path, name: str, version: str = "test-v1") -> Path:
    artifact_dir = root / name
    artifact_dir.mkdir()
    model_path = artifact_dir / f"{name}.json"
    manifest = {
        "canonical_model_path": str(model_path),
        "model_version": version,
        "query_col": "query_id",
        "date_col": "rebalance_date",
        "preprocessing": {"mode": "none", "clip_value": None},
    }
    (artifact_dir / "final_model_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (artifact_dir / "feature_columns.json").write_text(json.dumps(["feature_a"]), encoding="utf-8")
    model_path.write_text("{}", encoding="utf-8")
    return artifact_dir


def _write_summary(root: Path, selected_method: str = "weighted_rank_60_40") -> Path:
    summary_path = root / "ensemble_validation_summary.json"
    summary_path.write_text(json.dumps({"selected_method": selected_method}), encoding="utf-8")
    return summary_path


def _write_calibrator_bundle(root: Path, gate_pass: bool) -> Path:
    bundle_path = root / "calibrator_bundle.json"
    bundle_path.write_text(json.dumps({"model_regime_gate_pass": gate_pass}), encoding="utf-8")
    return bundle_path


class ModelScoringServiceTests(unittest.TestCase):
    def test_market_config_resolves_us_and_india_artifacts(self):
        self.assertEqual(normalize_model_market("US"), "US")
        self.assertEqual(normalize_model_market("in"), "INDIA")

        india_config = get_market_model_config("INDIA")

        self.assertEqual(india_config.market, "INDIA")
        self.assertIn("lambdamart_v3_bhavcopy", str(india_config.primary_artifact_dir))
        self.assertIn("final_model_artifacts_blended", str(india_config.challenger_artifact_dir))
        self.assertIsNone(india_config.calibrator_bundle_path)

    def test_relative_manifest_model_paths_do_not_depend_on_process_cwd(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            primary_dir = _write_bundle(root, "primary", version="primary-v1")
            challenger_dir = _write_bundle(root, "challenger", version="challenger-v1")
            summary_path = _write_summary(root)
            unrelated_cwd = root / "unrelated_cwd"
            unrelated_cwd.mkdir()

            for artifact_dir, model_name in (
                (primary_dir, "primary.json"),
                (challenger_dir, "challenger.json"),
            ):
                manifest_path = artifact_dir / "final_model_manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["canonical_model_path"] = f"legacy/worktree/path/{model_name}"
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            previous_cwd = Path.cwd()
            try:
                os.chdir(unrelated_cwd)
                service = ModelScoringService(
                    primary_artifact_dir=primary_dir,
                    challenger_artifact_dir=challenger_dir,
                    ensemble_summary_path=summary_path,
                )
            finally:
                os.chdir(previous_cwd)

            self.assertEqual(service.primary.model_path, primary_dir / "primary.json")
            self.assertEqual(service.challenger.model_path, challenger_dir / "challenger.json")

    def test_score_universe_applies_selected_weighted_ensemble(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            primary_dir = _write_bundle(root, "primary", version="primary-v1")
            challenger_dir = _write_bundle(root, "challenger", version="challenger-v1")
            summary_path = _write_summary(root, "weighted_rank_60_40")
            frame = pd.DataFrame(
                {
                    "query_id": ["Q1", "Q1", "Q1"],
                    "rebalance_date": pd.to_datetime(["2025-03-31"] * 3),
                    "ticker": ["A", "B", "C"],
                    "feature_a": [1.0, 2.0, 3.0],
                }
            )

            def fake_score(model_path, df, _feature_cols):
                scored = df.copy()
                if Path(model_path).name == "primary.json":
                    scored["prediction"] = [0.1, 0.5, 0.9]
                else:
                    scored["prediction"] = [0.9, 0.5, 0.1]
                return scored

            service = ModelScoringService(
                primary_artifact_dir=primary_dir,
                challenger_artifact_dir=challenger_dir,
                ensemble_summary_path=summary_path,
            )
            with patch("investment_research.analysis.fundamental.model_scorer._score_frame", side_effect=fake_score):
                scored = service.score_universe(frame)

        by_ticker = {row.ticker: row for row in scored.itertuples(index=False)}
        self.assertEqual(scored["ticker"].tolist(), ["C", "B", "A"])
        self.assertAlmostEqual(by_ticker["A"].model_ensemble_score, 0.4)
        self.assertAlmostEqual(by_ticker["B"].model_ensemble_score, 0.5)
        self.assertAlmostEqual(by_ticker["C"].model_ensemble_score, 0.6)
        self.assertEqual(by_ticker["C"].model_ensemble_method, "weighted_rank_60_40")
        self.assertEqual(by_ticker["C"].model_artifact_versions["primary"], "primary-v1")
        self.assertIsNone(by_ticker["C"].model_regime_gate_pass)

    def test_score_universe_emits_regime_gate_from_calibrator_bundle(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            primary_dir = _write_bundle(root, "primary", version="primary-v1")
            challenger_dir = _write_bundle(root, "challenger", version="challenger-v1")
            summary_path = _write_summary(root, "weighted_rank_60_40")
            calibrator_path = _write_calibrator_bundle(root, gate_pass=False)
            frame = pd.DataFrame(
                {
                    "query_id": ["Q1", "Q1"],
                    "ticker": ["A", "B"],
                    "feature_a": [1.0, 2.0],
                }
            )

            def fake_score(_model_path, df, _feature_cols):
                scored = df.copy()
                scored["prediction"] = [0.1, 0.9]
                return scored

            service = ModelScoringService(
                primary_artifact_dir=primary_dir,
                challenger_artifact_dir=challenger_dir,
                ensemble_summary_path=summary_path,
                calibrator_bundle_path=calibrator_path,
            )
            with patch("investment_research.analysis.fundamental.model_scorer._score_frame", side_effect=fake_score):
                scored = service.score_universe(frame)

        self.assertEqual(scored["model_regime_gate_pass"].tolist(), [False, False])

    def test_score_universe_requires_training_compatible_features(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            primary_dir = _write_bundle(root, "primary")
            challenger_dir = _write_bundle(root, "challenger")
            summary_path = _write_summary(root)
            frame = pd.DataFrame(
                {
                    "query_id": ["Q1"],
                    "ticker": ["A"],
                }
            )
            service = ModelScoringService(
                primary_artifact_dir=primary_dir,
                challenger_artifact_dir=challenger_dir,
                ensemble_summary_path=summary_path,
            )

            with self.assertRaisesRegex(ValueError, "feature_a"):
                service.score_universe(frame)

    def test_score_universe_rejects_unknown_validated_method(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            primary_dir = _write_bundle(root, "primary")
            challenger_dir = _write_bundle(root, "challenger")
            summary_path = _write_summary(root, "not_a_real_method")
            frame = pd.DataFrame(
                {
                    "query_id": ["Q1", "Q1"],
                    "ticker": ["A", "B"],
                    "feature_a": [1.0, 2.0],
                }
            )

            def fake_score(_model_path, df, _feature_cols):
                scored = df.copy()
                scored["prediction"] = [0.1, 0.9]
                return scored

            service = ModelScoringService(
                primary_artifact_dir=primary_dir,
                challenger_artifact_dir=challenger_dir,
                ensemble_summary_path=summary_path,
            )
            with patch("investment_research.analysis.fundamental.model_scorer._score_frame", side_effect=fake_score):
                with self.assertRaisesRegex(ValueError, "not_a_real_method"):
                    service.score_universe(frame)


if __name__ == "__main__":
    unittest.main()
