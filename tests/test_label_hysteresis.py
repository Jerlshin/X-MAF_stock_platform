import tempfile
import unittest
from pathlib import Path

from investment_research.orchestration.combiner.label_policy import (
    LabelPolicyStore,
    calibrate_band_half_width,
)
from investment_research.orchestration.combiner.schemas import ScoreContribution


def contribution(score: float) -> list[ScoreContribution]:
    return [
        ScoreContribution(
            key="fundamental_base",
            category="base",
            points=score,
            reason="fixture",
        )
    ]


class LabelHysteresisTests(unittest.TestCase):
    def test_band_is_calibrated_from_measured_noise(self):
        self.assertEqual(
            calibrate_band_half_width([0.01, 0.4, 1.25]),
            1.5,
        )

    def test_requires_distinct_dates_and_ignores_duplicate_evidence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = LabelPolicyStore(Path(tmpdir) / "history.sqlite")
            initial = store.apply(
                ticker="AAA",
                horizon="long_term",
                observation_date="2026-07-20",
                evidence_digest="e0",
                raw_score=49.0,
                raw_label="HOLD",
                component_hashes={"news": "n0"},
                contributions=contribution(49.0),
            )
            pending = store.apply(
                ticker="AAA",
                horizon="long_term",
                observation_date="2026-07-21",
                evidence_digest="e1",
                raw_score=51.6,
                raw_label="BUY",
                component_hashes={"news": "n1"},
                contributions=contribution(51.6),
            )
            duplicate = store.apply(
                ticker="AAA",
                horizon="long_term",
                observation_date="2026-07-22",
                evidence_digest="e1",
                raw_score=51.6,
                raw_label="BUY",
                component_hashes={"news": "n1"},
                contributions=contribution(51.6),
            )
            same_day = store.apply(
                ticker="AAA",
                horizon="long_term",
                observation_date="2026-07-21",
                evidence_digest="e2",
                raw_score=52.0,
                raw_label="BUY",
                component_hashes={"news": "n2"},
                contributions=contribution(52.0),
            )
            published = store.apply(
                ticker="AAA",
                horizon="long_term",
                observation_date="2026-07-22",
                evidence_digest="e3",
                raw_score=52.0,
                raw_label="BUY",
                component_hashes={"news": "n3"},
                contributions=contribution(52.0),
            )

            self.assertEqual(initial.published_label, "HOLD")
            self.assertEqual(pending.published_label, "HOLD")
            self.assertEqual(duplicate.published_label, "HOLD")
            self.assertIn("not advanced", duplicate.reason)
            self.assertEqual(same_day.published_label, "HOLD")
            self.assertEqual(published.published_label, "BUY")
            self.assertEqual(published.run_diff.changed_inputs, ["news"])

    def test_band_and_material_event_paths_are_explicit(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = LabelPolicyStore(Path(tmpdir) / "history.sqlite")
            store.apply(
                ticker="AAA",
                horizon="long_term",
                observation_date="2026-07-20",
                evidence_digest="e0",
                raw_score=49.0,
                raw_label="HOLD",
                component_hashes={},
                contributions=contribution(49.0),
            )
            inside = store.apply(
                ticker="AAA",
                horizon="long_term",
                observation_date="2026-07-21",
                evidence_digest="e1",
                raw_score=50.7,
                raw_label="BUY",
                component_hashes={},
                contributions=contribution(50.7),
            )
            bypass = store.apply(
                ticker="AAA",
                horizon="long_term",
                observation_date="2026-07-22",
                evidence_digest="e2",
                raw_score=50.8,
                raw_label="BUY",
                component_hashes={},
                contributions=contribution(50.8),
                material_event="earnings_filing",
            )

            self.assertEqual(inside.published_label, "HOLD")
            self.assertIn("stability band", inside.reason)
            self.assertEqual(bypass.published_label, "BUY")
            self.assertIn("earnings_filing", bypass.reason)


if __name__ == "__main__":
    unittest.main()
