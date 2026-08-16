"""Regression tests for the macOS XGBoost/OpenMP report crash."""

from __future__ import annotations

import os
import unittest

from investment_research.analysis.fundamental.model_scorer import ModelScoringService
from investment_research.api import _run_pipeline_isolated
from investment_research.platform.native_runtime import NATIVE_THREAD_ENV_VARS
from investment_research.pipeline.assembly.model_features import load_model_feature_frame
from investment_research.platform.settings.runtime import DEFAULT_INDIA_MODEL_FEATURE_PANEL


class NativeRuntimeTests(unittest.TestCase):
    def test_native_thread_defaults_are_configured_before_model_imports(self) -> None:
        for variable in NATIVE_THREAD_ENV_VARS:
            self.assertGreaterEqual(int(os.environ[variable]), 1)

    def test_report_worker_returns_python_errors_without_crashing_parent(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "At least one ticker is required"):
            _run_pipeline_isolated(
                {
                    "tickers": [],
                    "market": "INDIA",
                    "horizon": "long_term",
                }
            )

    @unittest.skipUnless(
        os.path.exists(DEFAULT_INDIA_MODEL_FEATURE_PANEL),
        "India LambdaMART panel has not been installed",
    )
    def test_india_ensemble_loads_and_scores_both_models(self) -> None:
        frame = load_model_feature_frame(
            DEFAULT_INDIA_MODEL_FEATURE_PANEL,
            ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS"],
        )
        result = ModelScoringService.for_market("INDIA").score_universe(frame)

        self.assertEqual(set(result["ticker"]), {"RELIANCE.NS", "TCS.NS", "HDFCBANK.NS"})
        self.assertTrue(result["model_ensemble_score"].notna().all())


if __name__ == "__main__":
    unittest.main()

