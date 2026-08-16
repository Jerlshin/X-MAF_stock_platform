import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from investment_research.analysis.fundamental.offline_calibrator import (
    SelectedScore,
    adaptive_expected_calibration_error,
    apply_rank_bin_calibrator,
    brier_skill_score,
    build_calibrator_bundle_from_frame,
    load_calibrator_bundle,
    resolve_selected_score,
    save_calibrator_bundle,
    trailing_rank_ic_gate,
)


def _calibration_panel() -> pd.DataFrame:
    rows = []
    labels_by_query = {
        "20240331": [-0.30, -0.20, -0.10, 0.20, 0.40],
        "20240630": [-0.40, -0.10, 0.05, 0.15, 0.35],
    }
    for query_id, labels in labels_by_query.items():
        for index, label in enumerate(labels, start=1):
            rows.append(
                {
                    "query_id": query_id,
                    "rebalance_date": pd.to_datetime(query_id),
                    "ticker": f"{query_id}_{index}",
                    "ensemble_zscore_average_equal": float(index),
                    "label_12m_excess": label,
                }
            )
    return pd.DataFrame(rows)


class OfflineCalibratorTests(unittest.TestCase):
    def test_resolve_selected_score_uses_ensemble_summary_method_columns(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_path = Path(tmpdir) / "ensemble_validation_summary.json"
            summary_path.write_text(
                json.dumps(
                    {
                        "selected_method": "zscore_average_equal",
                        "method_columns": {
                            "zscore_average_equal": "ensemble_zscore_average_equal",
                        },
                    }
                ),
                encoding="utf-8",
            )

            selected = resolve_selected_score(summary_path)

        self.assertEqual(selected.method, "zscore_average_equal")
        self.assertEqual(selected.score_col, "ensemble_zscore_average_equal")

    def test_build_bundle_fits_rank_percentile_bins_and_metrics(self):
        bundle = build_calibrator_bundle_from_frame(
            _calibration_panel(),
            selected_score=SelectedScore(
                method="zscore_average_equal",
                score_col="ensemble_zscore_average_equal",
            ),
            bin_count=5,
            regime_gate_threshold=0.03,
        )

        bins = bundle["fitted_parameters"]["bins"]
        self.assertEqual(bundle["calibration_method"], "rank_percentile_quantile_bin")
        self.assertEqual(bundle["selected_score_column"], "ensemble_zscore_average_equal")
        self.assertEqual(bundle["target_definition"]["name"], "outperform_12m")
        self.assertEqual(bundle["metrics"]["sample_count"], 10)
        self.assertEqual(bundle["metrics"]["positive_count"], 5)
        self.assertEqual(len(bins), 5)
        self.assertEqual([row["sample_count"] for row in bins], [2, 2, 2, 2, 2])
        self.assertEqual([row["hit_rate"] for row in bins], [0.0, 0.0, 0.5, 1.0, 1.0])
        self.assertTrue(bundle["metrics"]["monotonic_hit_rates"])
        self.assertIn("2024-03-31", bundle["base_rate_by_period"])
        self.assertEqual(len(bundle["ic_history"]), 2)
        self.assertTrue(bundle["model_regime_gate_pass"])

    def test_top_quartile_target_is_supported(self):
        bundle = build_calibrator_bundle_from_frame(
            _calibration_panel(),
            selected_score=SelectedScore(
                method="zscore_average_equal",
                score_col="ensemble_zscore_average_equal",
            ),
            target="top_quartile_12m",
            bin_count=5,
        )

        self.assertEqual(bundle["target_definition"]["name"], "top_quartile_12m")
        self.assertEqual(bundle["target_definition"]["target_col"], "target_top_quartile_12m")
        self.assertGreaterEqual(bundle["metrics"]["base_rate"], 0.0)
        self.assertLessEqual(bundle["metrics"]["base_rate"], 1.0)

    def test_apply_rank_bin_calibrator_returns_probability_bounds(self):
        bundle = build_calibrator_bundle_from_frame(
            _calibration_panel(),
            selected_score=SelectedScore(
                method="zscore_average_equal",
                score_col="ensemble_zscore_average_equal",
            ),
            bin_count=5,
        )

        probabilities = apply_rank_bin_calibrator([0.01, 0.45, 0.99], bundle)

        self.assertEqual(probabilities.tolist(), [0.0, 0.5, 1.0])
        self.assertTrue(((probabilities >= 0.0) & (probabilities <= 1.0)).all())

    def test_brier_skill_score_and_adaptive_ece_are_bounded_for_valid_inputs(self):
        y_true = [0, 0, 1, 1]
        y_prob = [0.25, 0.25, 0.75, 0.75]

        brier, baseline_brier, skill = brier_skill_score(y_true, y_prob, baseline_prob=0.5)
        ece = adaptive_expected_calibration_error(y_true, y_prob, bin_count=2)

        self.assertAlmostEqual(brier, 0.0625)
        self.assertAlmostEqual(baseline_brier, 0.25)
        self.assertAlmostEqual(skill, 0.75)
        self.assertAlmostEqual(ece, 0.25)

    def test_trailing_rank_ic_gate_fails_when_recent_signal_is_weak(self):
        gate = trailing_rank_ic_gate(
            [
                {"period": "2024-03-31", "rank_ic": 0.20},
                {"period": "2024-06-30", "rank_ic": 0.01},
                {"period": "2024-09-30", "rank_ic": -0.02},
            ],
            trailing_periods=2,
            threshold=0.03,
        )

        self.assertAlmostEqual(gate["trailing_rank_ic"], -0.005)
        self.assertFalse(gate["model_regime_gate_pass"])

    def test_bundle_save_load_round_trip(self):
        bundle = build_calibrator_bundle_from_frame(
            _calibration_panel(),
            selected_score=SelectedScore(
                method="zscore_average_equal",
                score_col="ensemble_zscore_average_equal",
            ),
            bin_count=5,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            path = save_calibrator_bundle(bundle, Path(tmpdir) / "calibrator_bundle.json")
            loaded = load_calibrator_bundle(path)

        self.assertEqual(loaded["bundle_version"], "calibrator_v1.0")
        self.assertEqual(loaded["metrics"]["sample_count"], 10)
        self.assertEqual(
            loaded["fitted_parameters"]["bins"],
            bundle["fitted_parameters"]["bins"],
        )


if __name__ == "__main__":
    unittest.main()
