import unittest
from pathlib import Path

import pandas as pd

from investment_research.models.fundamental.train_lambdamart_walk_forward import (
    DEFAULT_LABEL_EXPERIMENTS,
    _label_output_dir,
    aggregate_oos_metrics,
    apply_cross_sectional_preprocessing,
    build_walk_forward_folds,
    build_arg_parser,
    infer_purge_queries,
    parse_label_columns,
    resolve_label_experiments,
    unique_query_periods,
)


class LambdaMartWalkForwardTests(unittest.TestCase):
    def test_build_walk_forward_folds_uses_strictly_prior_train_and_val_windows(self):
        periods = pd.DataFrame(
            {
                "query_id": [f"Q{i}" for i in range(10)],
                "period": pd.date_range("2020-01-31", periods=10, freq="ME"),
            }
        )

        folds = build_walk_forward_folds(
            periods,
            min_train_queries=4,
            val_queries=2,
            test_queries=2,
            step_queries=2,
        )

        self.assertEqual(len(folds), 2)
        self.assertEqual(folds[0].train_queries, ["Q0", "Q1", "Q2", "Q3"])
        self.assertEqual(folds[0].val_queries, ["Q4", "Q5"])
        self.assertEqual(folds[0].test_queries, ["Q6", "Q7"])
        self.assertEqual(folds[1].train_queries, ["Q0", "Q1", "Q2", "Q3", "Q4", "Q5"])
        self.assertEqual(folds[1].val_queries, ["Q6", "Q7"])
        self.assertEqual(folds[1].test_queries, ["Q8", "Q9"])

    def test_build_walk_forward_folds_supports_purge_gap(self):
        periods = pd.DataFrame(
            {
                "query_id": [f"Q{i}" for i in range(14)],
                "period": pd.date_range("2020-01-31", periods=14, freq="QE"),
            }
        )

        folds = build_walk_forward_folds(
            periods,
            min_train_queries=4,
            val_queries=2,
            test_queries=2,
            step_queries=2,
            purge_queries=1,
        )

        self.assertEqual(folds[0].train_queries, ["Q0", "Q1", "Q2", "Q3"])
        self.assertEqual(folds[0].val_queries, ["Q5", "Q6"])
        self.assertEqual(folds[0].test_queries, ["Q8", "Q9"])

    def test_unique_query_periods_sorts_by_rebalance_date(self):
        frame = pd.DataFrame(
            {
                "query_id": ["B", "A", "C"],
                "rebalance_date": pd.to_datetime(["2020-02-29", "2020-01-31", "2020-03-31"]),
            }
        )

        periods = unique_query_periods(frame)

        self.assertEqual(periods["query_id"].tolist(), ["A", "B", "C"])

    def test_infer_purge_queries_matches_quarterly_horizons(self):
        periods = pd.DataFrame(
            {
                "query_id": [f"Q{i}" for i in range(12)],
                "period": pd.date_range("2020-03-31", periods=12, freq="QE"),
            }
        )

        self.assertEqual(infer_purge_queries(periods, "label_12m_excess"), 3)
        self.assertEqual(infer_purge_queries(periods, "label_6m_excess"), 1)
        self.assertEqual(infer_purge_queries(periods, "label_6m_excess_sector_demeaned"), 1)
        self.assertEqual(infer_purge_queries(periods, "label_blended_6m12m_excess"), 3)

    def test_cross_sectional_rank_preprocessing_stays_within_query(self):
        frame = pd.DataFrame(
            {
                "query_id": ["Q1", "Q1", "Q2", "Q2"],
                "feature": [10.0, 20.0, 100.0, 200.0],
            }
        )

        transformed = apply_cross_sectional_preprocessing(
            frame,
            feature_cols=["feature"],
            query_col="query_id",
            mode="rank",
        )

        self.assertEqual(transformed["feature"].round(6).tolist(), [0.0, 1.0, 0.0, 1.0])

    def test_aggregate_oos_metrics_reports_stability(self):
        rows = [
            {"test_ndcg@5": 0.4, "test_rank_ic": 0.1, "test_long_short_spread@5": -0.02},
            {"test_ndcg@5": 0.6, "test_rank_ic": 0.3, "test_long_short_spread@5": 0.04},
        ]

        summary = aggregate_oos_metrics(rows, metric_names=("ndcg@5", "rank_ic", "long_short_spread@5"))

        self.assertEqual(summary["fold_count"], 2)
        self.assertEqual(summary["average_oos_metrics"]["ndcg@5"], 0.5)
        self.assertEqual(summary["average_oos_metrics"]["icir"], 1.414214)
        self.assertEqual(summary["average_oos_metrics"]["ic_positive_rate"], 1.0)
        self.assertEqual(summary["fold_stability"]["rank_ic"]["positive_fold_rate"], 1.0)
        self.assertEqual(summary["fold_stability"]["long_short_spread@5"]["positive_fold_rate"], 0.5)

    def test_label_experiment_cli_resolution(self):
        parser = build_arg_parser()

        single = parser.parse_args([])
        self.assertEqual(resolve_label_experiments(single), ["label_12m_excess"])

        recommended = parser.parse_args(["--run-label-experiments"])
        self.assertEqual(resolve_label_experiments(recommended), list(DEFAULT_LABEL_EXPERIMENTS))

        explicit = parser.parse_args(["--label-cols", "label_a, label_b,label_a"])
        self.assertEqual(parse_label_columns(explicit.label_cols), ["label_a", "label_b", "label_a"])
        self.assertEqual(resolve_label_experiments(explicit), ["label_a", "label_b"])

    def test_label_experiment_output_dir_uses_label_name(self):
        self.assertEqual(
            str(_label_output_dir(Path("artifacts"), "label_blended_6m12m_excess")),
            "artifacts/label_blended_6m12m_excess",
        )


if __name__ == "__main__":
    unittest.main()
