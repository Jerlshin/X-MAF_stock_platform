"""Revalidate release-universe scores after annual/interim period corrections."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any

from investment_research.analysis.fundamental.feature_builder import build_feature_rows
from investment_research.analysis.fundamental.score_engine import score_feature_rows
from investment_research.data.projection.india.india_fundamental import IndiaFundamentalAdapter
from investment_research.data.projection.india import india_fundamental as india_fundamental_module


def _band(score: float) -> str:
    if score >= 65.0:
        return "STRONG BUY"
    if score >= 50.0:
        return "BUY"
    if score >= 35.0:
        return "HOLD"
    return "AVOID"


def validate(as_of_date: str, prior_audit: str | Path) -> dict[str, Any]:
    boundary_date = date.fromisoformat(str(as_of_date)[:10])
    known_by = datetime.combine(boundary_date, time.max, tzinfo=timezone.utc)
    prior_payload = json.loads(Path(prior_audit).read_text(encoding="utf-8"))
    prior = prior_payload.get("tickers", {})
    # The original Phase 3 audit is the versioned supported-universe contract.
    # A prepared model panel can legitimately contain fewer rows, so it must
    # not silently redefine this revalidation population.
    tickers = sorted(prior)
    adapter = IndiaFundamentalAdapter(
        allow_current_symbol_metadata=boundary_date == date.today(),
    )
    snapshots = adapter.snapshots(tickers, known_by=known_by)
    current = {
        row["ticker"]: row
        for row in score_feature_rows(build_feature_rows(snapshots))
    }
    # Reproduce only the superseded period predicate against the *same fresh
    # store*.  This separates the new backfill from the corrected period
    # semantics without permitting legacy behavior in production entrypoints.
    annual_predicate = india_fundamental_module._is_annual_period
    india_fundamental_module._is_annual_period = (  # type: ignore[assignment]
        lambda value: not str(value or "").strip().lower().startswith("quarter")
    )
    try:
        legacy_semantics_snapshots = adapter.snapshots(tickers, known_by=known_by)
    finally:
        india_fundamental_module._is_annual_period = annual_predicate
    fresh_store_legacy_semantics = {
        row["ticker"]: row
        for row in score_feature_rows(build_feature_rows(legacy_semantics_snapshots))
    }
    common = sorted(set(prior) & set(current))
    score_changes: list[dict[str, Any]] = []
    transitions: Counter[str] = Counter()
    eligibility_changes: list[dict[str, str]] = []
    for ticker in common:
        old = prior[ticker]
        old_score = float(old.get("after_score") or 0.0)
        legacy_score = float(
            fresh_store_legacy_semantics.get(ticker, {}).get("alpha_score") or 0.0
        )
        new_score = float(current[ticker].get("alpha_score") or 0.0)
        old_band = _band(old_score)
        new_band = _band(new_score)
        old_eligibility = str(old.get("after_eligibility") or "")
        new_eligibility = str(current[ticker].get("eligibility_status") or "")
        if old_eligibility != new_eligibility:
            eligibility_changes.append({
                "ticker": ticker,
                "before": old_eligibility,
                "after": new_eligibility,
            })
        delta = round(new_score - old_score, 2)
        backfill_delta = round(legacy_score - old_score, 2)
        period_delta = round(new_score - legacy_score, 2)
        if abs(delta) >= 0.01:
            dominant_cause = (
                "fresh_snapshot_backfill"
                if abs(backfill_delta) >= abs(period_delta)
                else "annual_interim_period_semantics"
            )
            score_changes.append({
                "ticker": ticker,
                "prior_v3_score": old_score,
                "fresh_store_legacy_semantics_score": legacy_score,
                "corrected_v3_score": new_score,
                "delta": delta,
                "fresh_snapshot_backfill_delta": backfill_delta,
                "annual_interim_period_semantics_delta": period_delta,
                "attribution_reconciles": round(backfill_delta + period_delta, 2) == delta,
                "dominant_cause": dominant_cause,
                "prior_band": old_band,
                "corrected_band": new_band,
                "band_changed": old_band != new_band,
            })
        if old_band != new_band:
            transitions[f"{old_band} -> {new_band}"] += 1

    annual_integrity_violations: list[dict[str, Any]] = []
    for snapshot in snapshots:
        raw_annual = {
            period
            for key, periods in snapshot.raw_statements.items()
            if key.startswith("annual_")
            for period in periods
        }
        raw_interim_only = {
            period
            for key, periods in snapshot.raw_statements.items()
            if key.startswith("quarterly_")
            for period in periods
        } - raw_annual
        annual_derived = {
            period
            for key, periods in snapshot.derived_metrics.items()
            if key.startswith("annual_") and isinstance(periods, dict)
            for period in periods
        }
        leaked = sorted(raw_interim_only & annual_derived)
        if leaked:
            annual_integrity_violations.append({
                "ticker": snapshot.ticker,
                "interim_periods_in_annual_series": leaked,
            })

    ordered_changes = sorted(
        score_changes,
        key=lambda item: (-abs(item["delta"]), item["ticker"]),
    )
    band_changes = sum(item["band_changed"] for item in score_changes)
    attribution_reconciles = all(
        item["attribution_reconciles"] for item in score_changes
    )
    dominant_causes = Counter(item["dominant_cause"] for item in score_changes)
    return {
        "as_of_date": str(as_of_date)[:10],
        "policy": "fundamental-rank-v3",
        "input_correction": "india-period-semantics-v1",
        "supported_universe": "NIFTY 500",
        "universe_count": len(tickers),
        "snapshot_count": len(snapshots),
        "prior_audit_tickers": len(prior),
        "comparable_tickers": len(common),
        "score_changes": len(score_changes),
        "band_changes": band_changes,
        "band_change_rate": band_changes / len(common) if common else None,
        "manual_review_threshold": 0.20,
        "manual_review_required": band_changes / len(common) > 0.20 if common else None,
        "mean_absolute_score_change": (
            sum(abs(item["delta"]) for item in score_changes) / len(common)
            if common else None
        ),
        "maximum_absolute_score_change": (
            max((abs(item["delta"]) for item in score_changes), default=0.0)
        ),
        "transitions": dict(sorted(transitions.items())),
        "eligibility_changes": eligibility_changes,
        "dominant_cause_counts": dict(sorted(dominant_causes.items())),
        "attribution_reconciles": attribution_reconciles,
        "annual_integrity_violations": annual_integrity_violations,
        "largest_25_changes": ordered_changes[:25],
        "passed": (
            len(tickers) == len(prior) == len(common)
            and len(snapshots) == len(tickers)
            and len(legacy_semantics_snapshots) == len(tickers)
            and attribution_reconciles
            and not annual_integrity_violations
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--as-of-date", default=date.today().isoformat())
    parser.add_argument(
        "--prior-audit",
        default="artifacts/release-evidence/2026-08-13/phase3_score_delta_2026-08-13.json",
    )
    args = parser.parse_args()
    print(json.dumps(validate(args.as_of_date, args.prior_audit), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
