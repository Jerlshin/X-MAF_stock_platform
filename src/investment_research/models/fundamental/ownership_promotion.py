"""Evidence gate for promoting ownership factors into model artifacts."""

from __future__ import annotations

import argparse
import json
import math
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd

from investment_research.analysis.ownership.model_features import (
    COMMON_OWNERSHIP_MODEL_FEATURES,
    INDIA_OWNERSHIP_MODEL_FEATURES,
    US_OWNERSHIP_MODEL_FEATURES,
)
from investment_research.models.fundamental.phase_feature_contracts import (
    normalize_phase_market,
)


OWNERSHIP_PROMOTION_SCHEMA = "ownership-promotion-evidence/v1"
OWNERSHIP_PROMOTION_FILENAME = "ownership_promotion_evidence.json"


class OwnershipPromotionError(ValueError):
    """Raised when ownership factors do not have valid promotion evidence."""


@dataclass(frozen=True)
class OwnershipPromotionThresholds:
    """Minimum evidence required before ownership can enter a final model.

    Defaults are deliberately conservative but CLI-configurable. They require
    three years of point-in-time history, meaningful cross-sectional coverage,
    at least five walk-forward folds, non-negative IC/NDCG deltas, and stable
    positive rank IC in at least half of candidate folds.
    """

    minimum_history_years: float = 3.0
    minimum_evidence_queries: int = 12
    minimum_evidence_coverage: float = 0.50
    minimum_walk_forward_folds: int = 5
    minimum_rank_ic_delta: float = 0.0
    minimum_ndcg10_delta: float = 0.0
    minimum_rank_ic_positive_fold_rate: float = 0.50

    def validate(self) -> None:
        if self.minimum_history_years < 0:
            raise ValueError("minimum_history_years must be non-negative")
        if self.minimum_evidence_queries < 1:
            raise ValueError("minimum_evidence_queries must be at least 1")
        if not 0.0 <= self.minimum_evidence_coverage <= 1.0:
            raise ValueError("minimum_evidence_coverage must be between 0 and 1")
        if self.minimum_walk_forward_folds < 1:
            raise ValueError("minimum_walk_forward_folds must be at least 1")
        if self.minimum_rank_ic_delta < 0:
            raise ValueError("minimum_rank_ic_delta must be non-negative")
        if self.minimum_ndcg10_delta < 0:
            raise ValueError("minimum_ndcg10_delta must be non-negative")
        if not 0.0 <= self.minimum_rank_ic_positive_fold_rate <= 1.0:
            raise ValueError(
                "minimum_rank_ic_positive_fold_rate must be between 0 and 1"
            )


def ownership_feature_columns_for_market(market: str) -> tuple[str, ...]:
    """Return the market-appropriate Phase 6 ownership disclosure columns."""

    normalized = normalize_phase_market(market)
    extensions = (
        INDIA_OWNERSHIP_MODEL_FEATURES
        if normalized == "INDIA"
        else US_OWNERSHIP_MODEL_FEATURES
    )
    return tuple(dict.fromkeys((*COMMON_OWNERSHIP_MODEL_FEATURES, *extensions)))


def _read_json_object(path: str | Path, *, description: str) -> dict[str, Any]:
    resolved = Path(path).expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"{description} not found: {resolved}")
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise OwnershipPromotionError(f"Invalid {description} JSON: {resolved}") from exc
    if not isinstance(payload, dict):
        raise OwnershipPromotionError(f"{description} must be a JSON object: {resolved}")
    return payload


def _read_panel(path: str | Path) -> pd.DataFrame:
    resolved = Path(path).expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Ownership candidate panel not found: {resolved}")
    if resolved.suffix.lower() == ".parquet":
        return pd.read_parquet(resolved)
    if resolved.suffix.lower() in {".csv", ".txt"}:
        return pd.read_csv(resolved)
    raise ValueError("Ownership candidate panel must be parquet or CSV")


def _finite_number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _metric(summary: Mapping[str, Any], name: str) -> float | None:
    metrics = summary.get("average_oos_metrics", {})
    if not isinstance(metrics, Mapping):
        return None
    return _finite_number(metrics.get(name))


def _positive_fold_rate(summary: Mapping[str, Any]) -> float | None:
    stability = summary.get("fold_stability", {})
    if not isinstance(stability, Mapping):
        return None
    rank_ic = stability.get("rank_ic", {})
    if not isinstance(rank_ic, Mapping):
        return None
    return _finite_number(rank_ic.get("positive_fold_rate"))


def _comparable_walk_forward_config(
    baseline: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> bool:
    """Require the comparison to use the same folds, label, and query unit."""

    baseline_folds = baseline.get("fold_config")
    candidate_folds = candidate.get("fold_config")
    if (
        not isinstance(baseline_folds, Mapping)
        or not baseline_folds
        or baseline_folds != candidate_folds
    ):
        return False
    baseline_training = baseline.get("training_config", {})
    candidate_training = candidate.get("training_config", {})
    if not isinstance(baseline_training, Mapping) or not isinstance(
        candidate_training, Mapping
    ):
        return False
    if not baseline_training or baseline_training != candidate_training:
        return False
    baseline_preprocessing = baseline.get("preprocessing")
    candidate_preprocessing = candidate.get("preprocessing")
    if (
        not isinstance(baseline_preprocessing, Mapping)
        or not baseline_preprocessing
        or baseline_preprocessing != candidate_preprocessing
    ):
        return False
    baseline_queries = baseline.get("query_count")
    candidate_queries = candidate.get("query_count")
    return (
        isinstance(baseline_queries, int)
        and baseline_queries > 0
        and baseline_queries == candidate_queries
    )


def _check(
    passed: bool,
    *,
    value: Any,
    requirement: Any,
) -> dict[str, Any]:
    return {
        "passed": bool(passed),
        "value": value,
        "requirement": requirement,
    }


def evaluate_ownership_promotion(
    panel: pd.DataFrame,
    *,
    market: str,
    baseline_summary: Mapping[str, Any],
    candidate_summary: Mapping[str, Any],
    thresholds: OwnershipPromotionThresholds | None = None,
    baseline_summary_path: str | Path | None = None,
    candidate_summary_path: str | Path | None = None,
) -> dict[str, Any]:
    """Evaluate PIT coverage and comparable walk-forward improvement."""

    thresholds = thresholds or OwnershipPromotionThresholds()
    thresholds.validate()
    normalized_market = normalize_phase_market(market)
    required_columns = {
        "rebalance_date",
        "query_id",
        "ownership_available_at",
        "ownership_evidence_available",
    }
    missing_columns = sorted(required_columns - set(panel.columns))

    if missing_columns:
        evidence = pd.Series(False, index=panel.index, dtype=bool)
        rebalance = pd.Series(pd.NaT, index=panel.index, dtype="datetime64[ns]")
        available = pd.Series(pd.NaT, index=panel.index, dtype="datetime64[ns]")
    else:
        evidence = pd.to_numeric(
            panel["ownership_evidence_available"], errors="coerce"
        ).fillna(0.0).gt(0.0)
        rebalance = pd.to_datetime(panel["rebalance_date"], errors="coerce")
        available = pd.to_datetime(panel["ownership_available_at"], errors="coerce")

    evidence_rows = int(evidence.sum())
    total_rows = int(len(panel))
    evidence_coverage = float(evidence_rows / total_rows) if total_rows else 0.0
    future_lineage_rows = int(
        (evidence & available.notna() & rebalance.notna() & available.gt(rebalance)).sum()
    )
    missing_lineage_rows = int((evidence & available.isna()).sum())
    evidence_dates = rebalance[evidence & rebalance.notna()]
    if evidence_dates.empty:
        first_evidence_date = None
        last_evidence_date = None
        history_years = 0.0
    else:
        first = pd.Timestamp(evidence_dates.min()).normalize()
        last = pd.Timestamp(evidence_dates.max()).normalize()
        first_evidence_date = first.date().isoformat()
        last_evidence_date = last.date().isoformat()
        history_years = float((last - first).days / 365.25)
    evidence_queries = int(panel.loc[evidence, "query_id"].nunique()) if "query_id" in panel else 0

    expected_ownership = set(ownership_feature_columns_for_market(normalized_market))
    present_ownership = {column for column in panel.columns if column.startswith("ownership_")}
    other_market_extensions = (
        set(US_OWNERSHIP_MODEL_FEATURES)
        if normalized_market == "INDIA"
        else set(INDIA_OWNERSHIP_MODEL_FEATURES)
    )
    missing_market_features = sorted(expected_ownership - present_ownership)
    forbidden_market_features = sorted(present_ownership & other_market_extensions)

    baseline_rank_ic = _metric(baseline_summary, "rank_ic")
    candidate_rank_ic = _metric(candidate_summary, "rank_ic")
    baseline_ndcg10 = _metric(baseline_summary, "ndcg@10")
    candidate_ndcg10 = _metric(candidate_summary, "ndcg@10")
    rank_ic_delta = (
        candidate_rank_ic - baseline_rank_ic
        if candidate_rank_ic is not None and baseline_rank_ic is not None
        else None
    )
    ndcg10_delta = (
        candidate_ndcg10 - baseline_ndcg10
        if candidate_ndcg10 is not None and baseline_ndcg10 is not None
        else None
    )
    candidate_folds = int(candidate_summary.get("fold_count") or 0)
    rank_ic_positive_fold_rate = _positive_fold_rate(candidate_summary)

    checks = {
        "required_panel_columns": _check(
            not missing_columns,
            value=missing_columns,
            requirement="no missing PIT ownership lineage columns",
        ),
        "market_ownership_contract": _check(
            not missing_market_features and not forbidden_market_features,
            value={
                "missing": missing_market_features,
                "forbidden_other_market": forbidden_market_features,
            },
            requirement=f"exact {normalized_market} Phase 6 ownership family",
        ),
        "pit_lineage": _check(
            future_lineage_rows == 0 and missing_lineage_rows == 0,
            value={
                "future_rows": future_lineage_rows,
                "evidence_without_available_at_rows": missing_lineage_rows,
            },
            requirement="ownership_available_at must exist and be <= rebalance_date",
        ),
        "evidence_coverage": _check(
            evidence_coverage >= thresholds.minimum_evidence_coverage,
            value=evidence_coverage,
            requirement=f">= {thresholds.minimum_evidence_coverage}",
        ),
        "pit_history_years": _check(
            history_years >= thresholds.minimum_history_years,
            value=history_years,
            requirement=f">= {thresholds.minimum_history_years}",
        ),
        "evidence_queries": _check(
            evidence_queries >= thresholds.minimum_evidence_queries,
            value=evidence_queries,
            requirement=f">= {thresholds.minimum_evidence_queries}",
        ),
        "comparable_walk_forward": _check(
            _comparable_walk_forward_config(baseline_summary, candidate_summary),
            value={
                "baseline_query_count": baseline_summary.get("query_count"),
                "candidate_query_count": candidate_summary.get("query_count"),
            },
            requirement=(
                "same fold config, training config, preprocessing, and query count"
            ),
        ),
        "walk_forward_folds": _check(
            candidate_folds >= thresholds.minimum_walk_forward_folds,
            value=candidate_folds,
            requirement=f">= {thresholds.minimum_walk_forward_folds}",
        ),
        "rank_ic_delta": _check(
            rank_ic_delta is not None
            and rank_ic_delta >= thresholds.minimum_rank_ic_delta,
            value=rank_ic_delta,
            requirement=f">= {thresholds.minimum_rank_ic_delta}",
        ),
        "ndcg_at_10_delta": _check(
            ndcg10_delta is not None
            and ndcg10_delta >= thresholds.minimum_ndcg10_delta,
            value=ndcg10_delta,
            requirement=f">= {thresholds.minimum_ndcg10_delta}",
        ),
        "rank_ic_positive_fold_rate": _check(
            rank_ic_positive_fold_rate is not None
            and rank_ic_positive_fold_rate
            >= thresholds.minimum_rank_ic_positive_fold_rate,
            value=rank_ic_positive_fold_rate,
            requirement=f">= {thresholds.minimum_rank_ic_positive_fold_rate}",
        ),
    }
    passed = all(check["passed"] for check in checks.values())
    return {
        "schema_version": OWNERSHIP_PROMOTION_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "market": normalized_market,
        "passed": passed,
        "thresholds": asdict(thresholds),
        "ownership_feature_columns": sorted(expected_ownership),
        "panel_evidence": {
            "rows": total_rows,
            "evidence_rows": evidence_rows,
            "evidence_coverage": evidence_coverage,
            "evidence_queries": evidence_queries,
            "first_evidence_date": first_evidence_date,
            "last_evidence_date": last_evidence_date,
            "history_years": history_years,
        },
        "walk_forward_comparison": {
            "baseline_rank_ic": baseline_rank_ic,
            "candidate_rank_ic": candidate_rank_ic,
            "rank_ic_delta": rank_ic_delta,
            "baseline_ndcg_at_10": baseline_ndcg10,
            "candidate_ndcg_at_10": candidate_ndcg10,
            "ndcg_at_10_delta": ndcg10_delta,
            "candidate_folds": candidate_folds,
            "rank_ic_positive_fold_rate": rank_ic_positive_fold_rate,
        },
        "sources": {
            "baseline_walk_forward_summary": (
                str(Path(baseline_summary_path).expanduser().resolve())
                if baseline_summary_path
                else None
            ),
            "candidate_walk_forward_summary": (
                str(Path(candidate_summary_path).expanduser().resolve())
                if candidate_summary_path
                else None
            ),
        },
        "checks": checks,
    }


def load_ownership_promotion_evidence(
    path: str | Path,
    *,
    expected_market: str | None = None,
    require_passed: bool = True,
) -> dict[str, Any]:
    """Load and strictly validate one ownership-promotion decision."""

    payload = _read_json_object(path, description="ownership promotion evidence")
    if payload.get("schema_version") != OWNERSHIP_PROMOTION_SCHEMA:
        raise OwnershipPromotionError(
            f"Unsupported ownership promotion schema: {payload.get('schema_version')!r}"
        )
    try:
        evidence_market = normalize_phase_market(payload.get("market"))
    except ValueError as exc:
        raise OwnershipPromotionError("Ownership promotion evidence has invalid market") from exc
    if expected_market and evidence_market != normalize_phase_market(expected_market):
        raise OwnershipPromotionError(
            f"Ownership promotion evidence market {evidence_market} does not match "
            f"{normalize_phase_market(expected_market)}"
        )
    approved_features = payload.get("ownership_feature_columns")
    if not isinstance(approved_features, list) or not all(
        isinstance(feature, str) for feature in approved_features
    ):
        raise OwnershipPromotionError(
            "Ownership promotion evidence has invalid ownership_feature_columns"
        )
    expected_features = set(ownership_feature_columns_for_market(evidence_market))
    if set(approved_features) != expected_features:
        raise OwnershipPromotionError(
            "Ownership promotion evidence feature contract does not match "
            f"the {evidence_market} Phase 6 ownership family"
        )
    checks = payload.get("checks")
    if not isinstance(checks, Mapping) or not checks:
        raise OwnershipPromotionError("Ownership promotion evidence has no checks")
    all_checks_passed = all(
        isinstance(check, Mapping) and check.get("passed") is True
        for check in checks.values()
    )
    if payload.get("passed") is True and not all_checks_passed:
        raise OwnershipPromotionError(
            "Ownership promotion evidence is inconsistent: passed=true with failed checks"
        )
    if require_passed and payload.get("passed") is not True:
        failed = [
            name
            for name, check in checks.items()
            if not isinstance(check, Mapping) or check.get("passed") is not True
        ]
        raise OwnershipPromotionError(
            f"Ownership promotion gate did not pass; failed checks: {failed}"
        )
    return payload


def validate_artifact_ownership_promotion(
    artifact_dir: str | Path,
    feature_columns: Sequence[str],
    *,
    expected_market: str | None = None,
) -> dict[str, Any] | None:
    """Fail closed when an artifact contains ownership without passed evidence."""

    ownership_features = sorted(
        {str(column) for column in feature_columns if str(column).startswith("ownership_")}
    )
    if not ownership_features:
        return None
    root = Path(artifact_dir).expanduser().resolve()
    evidence = load_ownership_promotion_evidence(
        root / OWNERSHIP_PROMOTION_FILENAME,
        expected_market=expected_market,
        require_passed=True,
    )
    approved_features = set(evidence.get("ownership_feature_columns") or ())
    unapproved = sorted(set(ownership_features) - approved_features)
    if unapproved:
        raise OwnershipPromotionError(
            f"Artifact contains ownership features not covered by promotion evidence: {unapproved}"
        )
    return evidence


def copy_ownership_promotion_evidence(
    source: str | Path,
    artifact_dir: str | Path,
    *,
    feature_columns: Sequence[str],
    expected_market: str | None = None,
) -> Path:
    """Validate and copy evidence into a final artifact bundle."""

    evidence = load_ownership_promotion_evidence(
        source,
        expected_market=expected_market,
        require_passed=True,
    )
    ownership_features = {
        str(column) for column in feature_columns if str(column).startswith("ownership_")
    }
    approved_features = set(evidence.get("ownership_feature_columns") or ())
    unapproved = sorted(ownership_features - approved_features)
    if unapproved:
        raise OwnershipPromotionError(
            f"Final model ownership features are not approved by evidence: {unapproved}"
        )
    destination = Path(artifact_dir).expanduser().resolve() / OWNERSHIP_PROMOTION_FILENAME
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(source).expanduser().resolve(), destination)
    return destination


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Evaluate whether PIT ownership history can be promoted into Phase 6 models."
    )
    parser.add_argument("--market", required=True, choices=("US", "IN", "INDIA"))
    parser.add_argument("--candidate-panel", required=True)
    parser.add_argument("--baseline-summary", required=True)
    parser.add_argument("--candidate-summary", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--minimum-history-years", type=float, default=3.0)
    parser.add_argument("--minimum-evidence-queries", type=int, default=12)
    parser.add_argument("--minimum-evidence-coverage", type=float, default=0.50)
    parser.add_argument("--minimum-walk-forward-folds", type=int, default=5)
    parser.add_argument("--minimum-rank-ic-delta", type=float, default=0.0)
    parser.add_argument("--minimum-ndcg10-delta", type=float, default=0.0)
    parser.add_argument(
        "--minimum-rank-ic-positive-fold-rate", type=float, default=0.50
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    baseline = _read_json_object(args.baseline_summary, description="baseline summary")
    candidate = _read_json_object(args.candidate_summary, description="candidate summary")
    thresholds = OwnershipPromotionThresholds(
        minimum_history_years=args.minimum_history_years,
        minimum_evidence_queries=args.minimum_evidence_queries,
        minimum_evidence_coverage=args.minimum_evidence_coverage,
        minimum_walk_forward_folds=args.minimum_walk_forward_folds,
        minimum_rank_ic_delta=args.minimum_rank_ic_delta,
        minimum_ndcg10_delta=args.minimum_ndcg10_delta,
        minimum_rank_ic_positive_fold_rate=args.minimum_rank_ic_positive_fold_rate,
    )
    report = evaluate_ownership_promotion(
        _read_panel(args.candidate_panel),
        market=args.market,
        baseline_summary=baseline,
        candidate_summary=candidate,
        thresholds=thresholds,
        baseline_summary_path=args.baseline_summary,
        candidate_summary_path=args.candidate_summary,
    )
    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), "passed": report["passed"]}, indent=2))
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
