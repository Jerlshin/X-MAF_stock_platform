"""Missing ownership evidence must disqualify a row, not the whole batch.

From the 2026-07-28 run: FEDERALBNK.NS had no filed ownership evidence, which
blocked the live model frame for BANKBARODA.NS and BANDHANBNK.NS as well, even
though both had ownership loaded. The Phase-5 requirement is a property of a
row, so only the unqualified rows should be excluded.
"""

from __future__ import annotations

import pandas as pd
import pytest

from investment_research.data.model_integrity import (
    BLOCKING_SEVERITY,
    WARNING_SEVERITY,
    ModelSafetyPolicy,
    assess_runtime_model_frame,
)


POLICY = ModelSafetyPolicy(
    market="INDIA",
    artifact_status="conditional",
    max_panel_age_days=120,
    reason_codes=(),
    required_runtime_lineage_columns=("price_as_of_date",),
    required_training_lineage_columns=(),
)

DECISION = "2026-07-28"
REBALANCE = "2026-06-30"


def _frame(evidence_flags: list[float]) -> pd.DataFrame:
    n = len(evidence_flags)
    return pd.DataFrame(
        {
            "ticker": [f"T{i}.NS" for i in range(n)],
            "rebalance_date": [pd.Timestamp(REBALANCE)] * n,
            "price_as_of_date": [pd.Timestamp(REBALANCE)] * n,
            "ownership_evidence_available": evidence_flags,
            "ownership_available_at": [pd.Timestamp("2026-06-15")] * n,
        }
    )


def _codes(safety) -> set[str]:
    return set(safety.finding_codes)


class TestPartialOwnershipEvidence:
    def test_one_missing_row_does_not_block_the_batch(self):
        safety = assess_runtime_model_frame(
            _frame([1.0, 1.0, 0.0]),
            market="INDIA",
            decision_date=DECISION,
            policy=POLICY,
        )
        assert safety.allowed is True
        assert "missing_runtime_ownership_evidence" not in _codes(safety)
        assert "dropped_rows_missing_ownership_evidence" in _codes(safety)

    def test_the_unqualified_row_is_reported_for_removal(self):
        frame = _frame([1.0, 1.0, 0.0])
        safety = assess_runtime_model_frame(
            frame, market="INDIA", decision_date=DECISION, policy=POLICY
        )
        assert len(safety.unscorable_rows) == 1
        dropped = frame.loc[list(safety.unscorable_rows)]
        assert list(dropped["ticker"]) == ["T2.NS"]
        # And the row really is excluded once the caller applies it.
        remaining = frame.drop(index=list(safety.unscorable_rows))
        assert len(remaining) == 2
        assert (remaining["ownership_evidence_available"] > 0).all()

    def test_the_drop_is_advisory_not_blocking(self):
        safety = assess_runtime_model_frame(
            _frame([1.0, 0.0]), market="INDIA", decision_date=DECISION, policy=POLICY
        )
        finding = next(
            f for f in safety.findings if f.code == "dropped_rows_missing_ownership_evidence"
        )
        assert finding.severity == WARNING_SEVERITY
        assert finding.details["affected_rows"] == 1
        assert finding.details["total_rows"] == 2

    def test_all_rows_missing_still_blocks(self):
        """The safety property is preserved: nothing scorable means no model."""
        safety = assess_runtime_model_frame(
            _frame([0.0, 0.0]), market="INDIA", decision_date=DECISION, policy=POLICY
        )
        assert safety.allowed is False
        assert "missing_runtime_ownership_evidence" in _codes(safety)
        blocking = next(
            f for f in safety.findings if f.code == "missing_runtime_ownership_evidence"
        )
        assert blocking.severity == BLOCKING_SEVERITY

    def test_fully_qualified_frame_drops_nothing(self):
        safety = assess_runtime_model_frame(
            _frame([1.0, 1.0]), market="INDIA", decision_date=DECISION, policy=POLICY
        )
        assert safety.allowed is True
        assert safety.unscorable_rows == ()
        assert "dropped_rows_missing_ownership_evidence" not in _codes(safety)

    def test_ownership_empty_row_is_never_silently_scored(self):
        """The original safety intent, restated as a per-row guarantee."""
        frame = _frame([1.0, 0.0, 1.0, 0.0])
        safety = assess_runtime_model_frame(
            frame, market="INDIA", decision_date=DECISION, policy=POLICY
        )
        surviving = frame.drop(index=list(safety.unscorable_rows))
        assert (surviving["ownership_evidence_available"] > 0).all()
        assert len(surviving) == 2


class TestUnrelatedBlockersStillFire:
    def test_stale_panel_still_blocks(self):
        frame = _frame([1.0, 1.0])
        frame["rebalance_date"] = pd.Timestamp("2025-03-31")
        frame["price_as_of_date"] = pd.Timestamp("2025-03-31")
        safety = assess_runtime_model_frame(
            frame, market="INDIA", decision_date=DECISION, policy=POLICY
        )
        assert safety.allowed is False
        assert "stale_model_panel" in _codes(safety)
        assert safety.panel_age_days == 484
