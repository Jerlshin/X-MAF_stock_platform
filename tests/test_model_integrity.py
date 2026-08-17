"""Tests for Phase 0 model-data quarantine and point-in-time audits."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from investment_research.analysis.model_integrity import (
    assess_runtime_model_frame,
    audit_model_panel,
    load_model_safety_policy,
)


class ModelSafetyPolicyTests(unittest.TestCase):
    def test_current_us_artifact_is_quarantined(self):
        policy = load_model_safety_policy("US")

        self.assertEqual(policy.artifact_status, "quarantined")
        self.assertFalse(policy.artifact_permitted)
        self.assertIn("us_v2_current_metadata_leakage", policy.reason_codes)

    def test_india_artifact_is_conditional_on_fresh_panel(self):
        policy = load_model_safety_policy("INDIA")

        self.assertEqual(policy.artifact_status, "conditional")
        self.assertTrue(policy.artifact_permitted)
        self.assertEqual(policy.required_runtime_lineage_columns, ("price_as_of_date",))

    def test_missing_policy_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_path = Path(tmpdir) / "does-not-exist.json"
            policy = load_model_safety_policy("US", config_path=missing_path)

        self.assertEqual(policy.artifact_status, "quarantined")
        self.assertFalse(policy.artifact_permitted)
        self.assertTrue(policy.reason_codes[0].startswith("model_safety_config_error:"))


class RuntimeModelSafetyTests(unittest.TestCase):
    def test_stale_india_panel_is_blocked(self):
        frame = pd.DataFrame(
            {
                "ticker": ["RELIANCE.NS"],
                "rebalance_date": ["2025-03-31"],
                "price_as_of_date": ["2025-03-31"],
            }
        )

        safety = assess_runtime_model_frame(
            frame,
            market="INDIA",
            decision_date="2026-07-20",
        )

        self.assertFalse(safety.allowed)
        self.assertIn("stale_model_panel", safety.finding_codes)
        self.assertEqual(safety.latest_rebalance_date, "2025-03-31")
        self.assertGreater(safety.panel_age_days, 120)

    def test_fresh_point_in_time_india_panel_is_allowed(self):
        frame = pd.DataFrame(
            {
                "ticker": ["RELIANCE.NS", "TCS.NS"],
                "rebalance_date": ["2026-06-30", "2026-06-30"],
                "price_as_of_date": ["2026-06-30", "2026-06-30"],
            }
        )

        safety = assess_runtime_model_frame(
            frame,
            market="INDIA",
            decision_date="2026-07-20",
        )

        self.assertTrue(safety.allowed)
        self.assertEqual(safety.panel_age_days, 20)
        self.assertEqual(safety.findings, ())

    def test_future_price_lineage_is_blocked(self):
        frame = pd.DataFrame(
            {
                "ticker": ["RELIANCE.NS"],
                "rebalance_date": ["2026-06-30"],
                "price_as_of_date": ["2026-07-01"],
            }
        )

        safety = assess_runtime_model_frame(
            frame,
            market="INDIA",
            decision_date="2026-07-20",
        )

        self.assertFalse(safety.allowed)
        self.assertIn("future_runtime_lineage", safety.finding_codes)


class HistoricalPanelAuditTests(unittest.TestCase):
    def test_us_audit_detects_missing_lineage_and_invariant_market_data(self):
        dates = pd.date_range("2024-03-31", periods=4, freq="QE")
        rows = []
        for ticker_number in range(25):
            for rebalance_date in dates:
                rows.append(
                    {
                        "ticker": f"T{ticker_number:02d}",
                        "rebalance_date": rebalance_date,
                        "sector": "Technology",
                        "market_cap": 1_000_000.0 + ticker_number,
                        "pe_ratio": 20.0 + ticker_number,
                        "pb_ratio": 4.0 + ticker_number,
                    }
                )

        report = audit_model_panel(pd.DataFrame(rows), market="US")
        codes = [finding.code for finding in report.findings]

        self.assertTrue(report.blocking)
        self.assertIn("artifact_quarantined", codes)
        self.assertIn("missing_training_lineage", codes)
        self.assertIn("suspicious_historical_invariance", codes)

    def test_well_lineaged_india_panel_has_no_blockers(self):
        rows = []
        for ticker_number in range(25):
            for rebalance_date in pd.date_range("2026-03-31", periods=2, freq="QE"):
                rows.append(
                    {
                        "ticker": f"I{ticker_number:02d}.NS",
                        "rebalance_date": rebalance_date,
                        "price_as_of_date": rebalance_date,
                        "membership_effective_from": "2026-01-01",
                        "membership_effective_to": "2026-12-31",
                        "membership_available_at": "2026-01-01",
                        "sector_as_of_date": "2026-01-01",
                        "sector": "Industrials",
                    }
                )

        report = audit_model_panel(
            pd.DataFrame(rows),
            market="INDIA",
            decision_date="2026-07-20",
        )

        self.assertFalse(report.blocking)
        self.assertEqual(report.warning_count, 0)


if __name__ == "__main__":
    unittest.main()
