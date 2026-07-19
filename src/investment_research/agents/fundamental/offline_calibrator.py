"""Offline calibration utilities for the LambdaMART fundamental agent.

The calibrator turns a validated ranking signal into historical frequency
metadata. It does not make the LambdaMART score a forecast; it records how
often comparable rank-percentile buckets beat a chosen historical target.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

import numpy as np
import pandas as pd

from investment_research.models.fundamental.compare_lambdamart_final_models import DEFAULT_OUTPUT_DIR


DEFAULT_ENSEMBLE_PREDICTIONS_PATH = (
    Path(DEFAULT_OUTPUT_DIR) / "ensemble_predictions.parquet"
)
DEFAULT_ENSEMBLE_SUMMARY_PATH = (
    Path(DEFAULT_OUTPUT_DIR) / "ensemble_validation_summary.json"
)
DEFAULT_CALIBRATOR_BUNDLE_PATH = Path(DEFAULT_OUTPUT_DIR) / "calibrator_bundle.json"
DEFAULT_TARGET = "outperform_12m"
DEFAULT_LABEL_COL = "label_12m_excess"
DEFAULT_QUERY_COL = "query_id"
DEFAULT_DATE_COL = "rebalance_date"
DEFAULT_BIN_COUNT = 5
DEFAULT_REGIME_GATE_THRESHOLD = 0.03
DEFAULT_TRAILING_IC_PERIODS = 2


@dataclass(frozen=True)
class CalibrationTarget:
    """Resolved binary target metadata used in the calibration bundle."""

    name: str
    label_col: str
    target_col: str
    description: str


@dataclass(frozen=True)
class SelectedScore:
    """Selected ensemble score metadata."""

    method: str
    score_col: str


def _json_default(value: Any) -> Any:
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        parsed = float(value)
        return None if math.isnan(parsed) else parsed
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if pd.isna(value):
        return None
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _round_float(value: Any, digits: int = 6) -> float | None:
    if value is None:
        return None
    parsed = float(value)
    if math.isnan(parsed):
        return None
    return round(parsed, digits)


def _read_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_selected_score(
    ensemble_summary_path: str | Path | None = DEFAULT_ENSEMBLE_SUMMARY_PATH,
    selected_method: str | None = None,
    selected_score_col: str | None = None,
) -> SelectedScore:
    """Resolve the selected ensemble method and prediction column."""
    if selected_score_col:
        return SelectedScore(method=selected_method or "custom", score_col=selected_score_col)

    if ensemble_summary_path is None:
        raise ValueError("selected_score_col is required when no ensemble summary path is provided.")

    summary_path = Path(ensemble_summary_path)
    if not summary_path.exists():
        raise FileNotFoundError(f"Missing ensemble validation summary: {summary_path}")

    summary = _read_json(summary_path)
    method = selected_method or summary.get("selected_method")
    method_columns = summary.get("method_columns", {})
    if not method:
        raise ValueError(f"Ensemble summary has no selected_method: {summary_path}")
    if method not in method_columns:
        raise ValueError(
            f"Selected method {method!r} is not in method_columns. "
            f"Available methods: {sorted(method_columns)}"
        )
    return SelectedScore(method=str(method), score_col=str(method_columns[method]))


def resolve_target(
    frame: pd.DataFrame,
    target: str = DEFAULT_TARGET,
    label_col: str = DEFAULT_LABEL_COL,
    query_col: str = DEFAULT_QUERY_COL,
) -> tuple[pd.DataFrame, CalibrationTarget]:
    """Attach a binary calibration target to a frame."""
    if label_col not in frame.columns:
        raise ValueError(f"Calibration frame is missing label column: {label_col}")
    if query_col not in frame.columns:
        raise ValueError(f"Calibration frame is missing query column: {query_col}")

    calibrated = frame.copy()
    if target == "outperform_12m":
        target_col = "target_outperform_12m"
        calibrated[target_col] = (calibrated[label_col].astype(float) > 0.0).astype(int)
        metadata = CalibrationTarget(
            name=target,
            label_col=label_col,
            target_col=target_col,
            description=f"{label_col} > 0",
        )
    elif target == "top_quartile_12m":
        target_col = "target_top_quartile_12m"
        ranks = calibrated.groupby(query_col, sort=False)[label_col].rank(
            method="average",
            ascending=True,
            pct=True,
        )
        calibrated[target_col] = (ranks >= 0.75).astype(int)
        metadata = CalibrationTarget(
            name=target,
            label_col=label_col,
            target_col=target_col,
            description=f"{label_col} ranks in the top quartile within {query_col}",
        )
    else:
        raise ValueError(
            f"Unsupported calibration target {target!r}. "
            "Supported targets: outperform_12m, top_quartile_12m."
        )
    return calibrated, metadata


def attach_score_rank_percentile(
    frame: pd.DataFrame,
    score_col: str,
    query_col: str = DEFAULT_QUERY_COL,
    output_col: str = "score_rank_percentile",
) -> pd.DataFrame:
    """Attach query-local score rank percentiles where higher means better."""
    if score_col not in frame.columns:
        raise ValueError(f"Calibration frame is missing score column: {score_col}")
    if query_col not in frame.columns:
        raise ValueError(f"Calibration frame is missing query column: {query_col}")

    ranked = frame.copy()
    ranked[output_col] = (
        ranked.groupby(query_col, sort=False)[score_col]
        .rank(method="average", ascending=True, pct=True)
        .astype(float)
    )
    return ranked


def assign_rank_percentile_bins(
    values: Iterable[float],
    bin_count: int = DEFAULT_BIN_COUNT,
) -> pd.Series:
    """Assign rank-percentile values to stable equal-frequency-style bins."""
    if bin_count < 2:
        raise ValueError("bin_count must be at least 2.")
    series = pd.Series(values, dtype=float)
    bins = np.ceil(series.clip(lower=0.0, upper=1.0) * bin_count).astype("Int64")
    bins = bins.clip(lower=1, upper=bin_count)
    return bins.astype(int)


def brier_score(y_true: Sequence[int | float], y_prob: Sequence[int | float]) -> float:
    y = np.asarray(y_true, dtype=float)
    p = np.asarray(y_prob, dtype=float)
    if y.size == 0:
        return 0.0
    return float(np.mean((p - y) ** 2))


def brier_skill_score(
    y_true: Sequence[int | float],
    y_prob: Sequence[int | float],
    baseline_prob: float,
) -> tuple[float, float, float]:
    """Return brier, baseline brier, and Brier Skill Score."""
    y = np.asarray(y_true, dtype=float)
    if y.size == 0:
        return 0.0, 0.0, 0.0
    baseline = np.repeat(float(baseline_prob), y.size)
    brier = brier_score(y, y_prob)
    baseline_brier = brier_score(y, baseline)
    skill = 0.0 if baseline_brier == 0 else 1.0 - (brier / baseline_brier)
    return float(brier), float(baseline_brier), float(skill)


def adaptive_expected_calibration_error(
    y_true: Sequence[int | float],
    y_prob: Sequence[int | float],
    bin_count: int = DEFAULT_BIN_COUNT,
) -> float:
    """Compute equal-count-bin expected calibration error."""
    frame = pd.DataFrame({"y": list(y_true), "p": list(y_prob)}).dropna()
    if frame.empty:
        return 0.0

    ranked_bins = assign_rank_percentile_bins(
        frame["p"].rank(method="average", ascending=True, pct=True),
        bin_count=bin_count,
    )
    frame["bin"] = ranked_bins.to_numpy()
    total = float(len(frame))
    ece = 0.0
    for _, group in frame.groupby("bin", sort=True):
        ece += (len(group) / total) * abs(float(group["p"].mean()) - float(group["y"].mean()))
    return float(ece)


def historical_bucket(hit_rate: float, base_rate: float) -> str:
    """Name a calibration bucket by historical tendency, not confidence."""
    if hit_rate >= base_rate + 0.10:
        return "HISTORICALLY_STRONG"
    if hit_rate <= base_rate - 0.10:
        return "HISTORICALLY_WEAK"
    return "HISTORICALLY_MODERATE"


def fit_rank_bin_calibrator(
    frame: pd.DataFrame,
    target_col: str,
    score_rank_col: str = "score_rank_percentile",
    bin_count: int = DEFAULT_BIN_COUNT,
) -> tuple[List[Dict[str, Any]], pd.Series]:
    """Fit a transparent rank-percentile bin calibrator."""
    required = {target_col, score_rank_col}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"Calibration frame is missing required columns: {missing}")

    work = frame[[target_col, score_rank_col]].dropna().copy()
    work["calibration_bin"] = assign_rank_percentile_bins(work[score_rank_col], bin_count=bin_count)
    base_rate = float(work[target_col].mean()) if not work.empty else 0.0

    rows: List[Dict[str, Any]] = []
    for bin_index in range(1, bin_count + 1):
        group = work[work["calibration_bin"].eq(bin_index)]
        sample_count = int(len(group))
        positive_count = int(group[target_col].sum()) if sample_count else 0
        hit_rate = float(positive_count / sample_count) if sample_count else base_rate
        rows.append(
            {
                "bin_index": bin_index,
                "score_min": _round_float(group[score_rank_col].min()) if sample_count else None,
                "score_max": _round_float(group[score_rank_col].max()) if sample_count else None,
                "sample_count": sample_count,
                "positive_count": positive_count,
                "hit_rate": _round_float(hit_rate),
                "calibration_bucket": historical_bucket(hit_rate, base_rate),
            }
        )

    probabilities = work["calibration_bin"].map(
        {row["bin_index"]: row["hit_rate"] for row in rows}
    ).astype(float)
    return rows, probabilities


def _is_monotonic_non_decreasing(values: Sequence[float | None]) -> bool:
    cleaned = [float(value) for value in values if value is not None]
    return all(left <= right for left, right in zip(cleaned, cleaned[1:]))


def _period_key(row: pd.Series, query_col: str, date_col: str) -> str:
    if date_col in row.index and pd.notna(row[date_col]):
        return pd.Timestamp(row[date_col]).date().isoformat()
    return str(row[query_col])


def _period_order(frame: pd.DataFrame, query_col: str, date_col: str) -> pd.DataFrame:
    if date_col in frame.columns:
        periods = (
            frame[[query_col, date_col]]
            .drop_duplicates(subset=[query_col])
            .assign(_period_sort=lambda df: pd.to_datetime(df[date_col]))
            .sort_values("_period_sort")
        )
    else:
        periods = frame[[query_col]].drop_duplicates().assign(_period_sort=lambda df: df[query_col].astype(str))
    return periods


def per_period_base_rates(
    frame: pd.DataFrame,
    target_col: str,
    query_col: str = DEFAULT_QUERY_COL,
    date_col: str = DEFAULT_DATE_COL,
) -> Dict[str, float]:
    rates: Dict[str, float] = {}
    periods = _period_order(frame, query_col, date_col)
    for _, period in periods.iterrows():
        group = frame[frame[query_col].eq(period[query_col])]
        rates[_period_key(period, query_col, date_col)] = _round_float(group[target_col].mean()) or 0.0
    return rates


def per_period_hit_rates(
    frame: pd.DataFrame,
    target_col: str,
    score_rank_col: str = "score_rank_percentile",
    query_col: str = DEFAULT_QUERY_COL,
    date_col: str = DEFAULT_DATE_COL,
    bin_count: int = DEFAULT_BIN_COUNT,
) -> Dict[str, List[Dict[str, Any]]]:
    result: Dict[str, List[Dict[str, Any]]] = {}
    periods = _period_order(frame, query_col, date_col)
    for _, period in periods.iterrows():
        group = frame[frame[query_col].eq(period[query_col])].copy()
        rows, _ = fit_rank_bin_calibrator(
            group,
            target_col=target_col,
            score_rank_col=score_rank_col,
            bin_count=bin_count,
        )
        result[_period_key(period, query_col, date_col)] = rows
    return result


def rank_ic_history(
    frame: pd.DataFrame,
    label_col: str,
    score_col: str,
    query_col: str = DEFAULT_QUERY_COL,
    date_col: str = DEFAULT_DATE_COL,
) -> List[Dict[str, Any]]:
    """Compute per-period Spearman rank correlation for regime gating."""
    required = {label_col, score_col, query_col}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"Calibration frame is missing required columns: {missing}")

    rows: List[Dict[str, Any]] = []
    periods = _period_order(frame, query_col, date_col)
    for _, period in periods.iterrows():
        group = frame[frame[query_col].eq(period[query_col])].dropna(subset=[label_col, score_col])
        if len(group) < 2:
            rank_ic = 0.0
        else:
            rank_ic = group[label_col].rank(method="average").corr(
                group[score_col].rank(method="average")
            )
            rank_ic = 0.0 if pd.isna(rank_ic) else float(rank_ic)
        rows.append(
            {
                "period": _period_key(period, query_col, date_col),
                "query_id": str(period[query_col]),
                "rank_ic": _round_float(rank_ic),
                "sample_count": int(len(group)),
            }
        )
    return rows


def trailing_rank_ic_gate(
    ic_history: Sequence[Dict[str, Any]],
    trailing_periods: int = DEFAULT_TRAILING_IC_PERIODS,
    threshold: float = DEFAULT_REGIME_GATE_THRESHOLD,
) -> Dict[str, Any]:
    """Summarize recent Rank IC into a simple regime-trust gate."""
    if trailing_periods < 1:
        raise ValueError("trailing_periods must be at least 1.")
    values = [
        float(row["rank_ic"])
        for row in ic_history[-trailing_periods:]
        if row.get("rank_ic") is not None
    ]
    trailing = float(np.mean(values)) if values else 0.0
    return {
        "trailing_rank_ic": _round_float(trailing),
        "trailing_rank_ic_periods": int(len(values)),
        "regime_gate_threshold": float(threshold),
        "model_regime_gate_pass": bool(trailing >= threshold),
    }


def build_calibrator_bundle_from_frame(
    frame: pd.DataFrame,
    selected_score: SelectedScore,
    target: str = DEFAULT_TARGET,
    label_col: str = DEFAULT_LABEL_COL,
    query_col: str = DEFAULT_QUERY_COL,
    date_col: str = DEFAULT_DATE_COL,
    bin_count: int = DEFAULT_BIN_COUNT,
    source_artifact_paths: Dict[str, str] | None = None,
    regime_gate_threshold: float = DEFAULT_REGIME_GATE_THRESHOLD,
    trailing_ic_periods: int = DEFAULT_TRAILING_IC_PERIODS,
) -> Dict[str, Any]:
    """Build a JSON-serializable calibration bundle from predictions."""
    working = frame.dropna(subset=[selected_score.score_col, label_col]).copy()
    if working.empty:
        raise ValueError("No usable rows remain after dropping missing score/label values.")

    working = attach_score_rank_percentile(
        working,
        score_col=selected_score.score_col,
        query_col=query_col,
    )
    working, target_meta = resolve_target(
        working,
        target=target,
        label_col=label_col,
        query_col=query_col,
    )
    bin_rows, fitted_probabilities = fit_rank_bin_calibrator(
        working,
        target_col=target_meta.target_col,
        bin_count=bin_count,
    )

    y_true = working[target_meta.target_col].astype(float).to_numpy()
    y_prob = fitted_probabilities.to_numpy(dtype=float)
    base_rate = float(np.mean(y_true)) if y_true.size else 0.0
    brier, baseline_brier, skill = brier_skill_score(y_true, y_prob, base_rate)
    ece = adaptive_expected_calibration_error(y_true, y_prob, bin_count=bin_count)
    ic_rows = rank_ic_history(
        working,
        label_col=label_col,
        score_col=selected_score.score_col,
        query_col=query_col,
        date_col=date_col,
    )
    gate = trailing_rank_ic_gate(
        ic_rows,
        trailing_periods=trailing_ic_periods,
        threshold=regime_gate_threshold,
    )
    hit_rates = [row["hit_rate"] for row in bin_rows]

    return {
        "bundle_version": "calibrator_v1.0",
        "created_timestamp": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "source_artifact_paths": source_artifact_paths or {},
        "selected_ensemble_method": selected_score.method,
        "selected_score_column": selected_score.score_col,
        "score_transform": "query_rank_percentile",
        "target_definition": asdict(target_meta),
        "calibration_method": "rank_percentile_quantile_bin",
        "bin_count": int(bin_count),
        "fitted_parameters": {
            "bins": bin_rows,
        },
        "metrics": {
            "sample_count": int(len(working)),
            "positive_count": int(np.sum(y_true)),
            "base_rate": _round_float(base_rate),
            "brier_score": _round_float(brier),
            "brier_baseline": _round_float(baseline_brier),
            "brier_skill_score": _round_float(skill),
            "adaptive_ece": _round_float(ece),
            "monotonic_hit_rates": _is_monotonic_non_decreasing(hit_rates),
        },
        "per_period_hit_rates": per_period_hit_rates(
            working,
            target_col=target_meta.target_col,
            query_col=query_col,
            date_col=date_col,
            bin_count=bin_count,
        ),
        "base_rate_by_period": per_period_base_rates(
            working,
            target_col=target_meta.target_col,
            query_col=query_col,
            date_col=date_col,
        ),
        "ic_history": ic_rows,
        **gate,
    }


def build_calibrator_bundle(
    predictions_path: str | Path = DEFAULT_ENSEMBLE_PREDICTIONS_PATH,
    ensemble_summary_path: str | Path | None = DEFAULT_ENSEMBLE_SUMMARY_PATH,
    selected_method: str | None = None,
    selected_score_col: str | None = None,
    target: str = DEFAULT_TARGET,
    label_col: str = DEFAULT_LABEL_COL,
    query_col: str = DEFAULT_QUERY_COL,
    date_col: str = DEFAULT_DATE_COL,
    bin_count: int = DEFAULT_BIN_COUNT,
    regime_gate_threshold: float = DEFAULT_REGIME_GATE_THRESHOLD,
    trailing_ic_periods: int = DEFAULT_TRAILING_IC_PERIODS,
) -> Dict[str, Any]:
    """Load prediction artifacts and build a calibration bundle."""
    predictions = Path(predictions_path)
    if not predictions.exists():
        raise FileNotFoundError(f"Missing calibration predictions parquet: {predictions}")

    selected_score = resolve_selected_score(
        ensemble_summary_path=ensemble_summary_path,
        selected_method=selected_method,
        selected_score_col=selected_score_col,
    )
    frame = pd.read_parquet(predictions)
    source_paths = {"predictions": str(predictions)}
    if ensemble_summary_path is not None:
        source_paths["ensemble_summary"] = str(Path(ensemble_summary_path))
    return build_calibrator_bundle_from_frame(
        frame,
        selected_score=selected_score,
        target=target,
        label_col=label_col,
        query_col=query_col,
        date_col=date_col,
        bin_count=bin_count,
        source_artifact_paths=source_paths,
        regime_gate_threshold=regime_gate_threshold,
        trailing_ic_periods=trailing_ic_periods,
    )


def save_calibrator_bundle(bundle: Dict[str, Any], output_path: str | Path) -> Path:
    """Save a calibration bundle as stable JSON."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(bundle, indent=2, sort_keys=True, default=_json_default),
        encoding="utf-8",
    )
    return path


def load_calibrator_bundle(path: str | Path) -> Dict[str, Any]:
    """Load a saved calibration bundle."""
    return _read_json(Path(path))


def apply_rank_bin_calibrator(
    rank_percentiles: Iterable[float],
    bundle: Dict[str, Any],
) -> pd.Series:
    """Apply a saved rank-percentile bin calibrator to runtime ranks."""
    bins = bundle.get("fitted_parameters", {}).get("bins", [])
    if not bins:
        raise ValueError("Calibrator bundle has no fitted bin parameters.")

    bin_count = int(bundle.get("bin_count", len(bins)))
    probabilities = {int(row["bin_index"]): float(row["hit_rate"]) for row in bins}
    assigned = assign_rank_percentile_bins(rank_percentiles, bin_count=bin_count)
    return assigned.map(probabilities).astype(float).clip(lower=0.0, upper=1.0)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build the fundamental agent calibration bundle.")
    parser.add_argument("--predictions", default=str(DEFAULT_ENSEMBLE_PREDICTIONS_PATH))
    parser.add_argument("--ensemble-summary", default=str(DEFAULT_ENSEMBLE_SUMMARY_PATH))
    parser.add_argument("--selected-method", default=None)
    parser.add_argument("--selected-score-col", default=None)
    parser.add_argument("--target", default=DEFAULT_TARGET, choices=["outperform_12m", "top_quartile_12m"])
    parser.add_argument("--label-col", default=DEFAULT_LABEL_COL)
    parser.add_argument("--query-col", default=DEFAULT_QUERY_COL)
    parser.add_argument("--date-col", default=DEFAULT_DATE_COL)
    parser.add_argument("--bins", type=int, default=DEFAULT_BIN_COUNT)
    parser.add_argument("--regime-gate-threshold", type=float, default=DEFAULT_REGIME_GATE_THRESHOLD)
    parser.add_argument("--trailing-ic-periods", type=int, default=DEFAULT_TRAILING_IC_PERIODS)
    parser.add_argument("--output", default=str(DEFAULT_CALIBRATOR_BUNDLE_PATH))
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_arg_parser().parse_args(argv)
    summary_path = None if args.selected_score_col and not args.ensemble_summary else args.ensemble_summary
    bundle = build_calibrator_bundle(
        predictions_path=args.predictions,
        ensemble_summary_path=summary_path,
        selected_method=args.selected_method,
        selected_score_col=args.selected_score_col,
        target=args.target,
        label_col=args.label_col,
        query_col=args.query_col,
        date_col=args.date_col,
        bin_count=args.bins,
        regime_gate_threshold=args.regime_gate_threshold,
        trailing_ic_periods=args.trailing_ic_periods,
    )
    output_path = save_calibrator_bundle(bundle, args.output)
    metrics = bundle["metrics"]
    print(
        f"Saved calibrator bundle to {output_path} | "
        f"target={bundle['target_definition']['name']} | "
        f"method={bundle['calibration_method']} | "
        f"base_rate={metrics['base_rate']} | "
        f"brier={metrics['brier_score']} | "
        f"bss={metrics['brier_skill_score']} | "
        f"regime_gate_pass={bundle['model_regime_gate_pass']}"
    )


if __name__ == "__main__":
    main()
