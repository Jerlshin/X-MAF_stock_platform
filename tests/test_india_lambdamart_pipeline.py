import unittest
from types import SimpleNamespace

import pandas as pd

from investment_research.data.fundamental.evaluate_india_dataset import winsorize_labels_by_query
from investment_research.models.fundamental.train_india_lambdamart import (
    _feature_exclusions,
    _normalize_stages,
)


class IndiaLambdaMartPipelineTests(unittest.TestCase):
    def test_winsorize_labels_by_query_clips_within_each_query(self):
        frame = pd.DataFrame(
            {
                "query_id": ["Q1", "Q1", "Q1", "Q2", "Q2", "Q2"],
                "label_12m_excess": [-1.0, 0.0, 10.0, -5.0, 1.0, 2.0],
            }
        )

        clipped, summary = winsorize_labels_by_query(
            frame,
            ["label_12m_excess"],
            quantile=0.25,
            query_col="query_id",
        )

        self.assertTrue(summary["enabled"])
        self.assertLess(clipped.loc[2, "label_12m_excess"], frame.loc[2, "label_12m_excess"])
        self.assertGreater(clipped.loc[3, "label_12m_excess"], frame.loc[3, "label_12m_excess"])
        self.assertEqual(summary["labels"]["label_12m_excess"]["rows_clipped_low"], 2)
        self.assertEqual(summary["labels"]["label_12m_excess"]["rows_clipped_high"], 2)

    def test_feature_exclusions_add_delivery_features_when_policy_is_drop(self):
        args = SimpleNamespace(
            drop_features="avg_volume_3m,custom_feature",
            delivery_feature_policy="drop",
        )

        exclusions = _feature_exclusions(args)

        self.assertIn("avg_delivery_qty_3m", exclusions)
        self.assertIn("avg_delivery_pct_3m", exclusions)
        self.assertIn("avg_volume_3m", exclusions)
        self.assertIn("custom_feature", exclusions)

    def test_normalize_stages_accepts_aliases_and_full(self):
        self.assertEqual(
            _normalize_stages("eval,wf,labels,finals,compare"),
            ["evaluate", "walk_forward", "label_experiments", "final", "comparison"],
        )
        self.assertEqual(
            _normalize_stages("full"),
            ["evaluate", "walk_forward", "label_experiments", "final", "comparison"],
        )


if __name__ == "__main__":
    unittest.main()
