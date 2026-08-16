"""Walk-forward trainer for the LambdaMART fundamental ranking model."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Sequence

import numpy as np
import pandas as pd

from investment_research.platform.paths import US_DATASETS_ROOT, US_MODEL_ARTIFACTS_ROOT

try:
    from investment_research.models.fundamental.lambdamart_common import infer_feature_columns
    from investment_research.models.fundamental.train_lambdamart import DEFAULT_PARAMS, _load_frame, build_xgb_params, train_model
except ModuleNotFoundError:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from investment_research.models.fundamental.lambdamart_common import infer_feature_columns
    from investment_research.models.fundamental.train_lambdamart import DEFAULT_PARAMS, _load_frame, build_xgb_params, train_model


SUMMARY_METRICS = (
    "ndcg@1",
    "ndcg@3",
    "ndcg@5",
    "ndcg@10",
    "rank_ic",
    "top_k_mean_label@1",
    "top_k_mean_label@3",
    "top_k_mean_label@5",
    "top_k_mean_label@10",
    "long_short_spread@1",
    "long_short_spread@3",
    "long_short_spread@5",
    "long_short_spread@10",
)

DEFAULT_LABEL_EXPERIMENTS = (
    "label_6m_excess",
    "label_blended_6m12m_excess",
    "label_12m_excess_sector_demeaned",
    "label_blended_6m12m_excess_sector_demeaned",
)

_DEFAULT_DATA_DIR = US_DATASETS_ROOT / "lambdamart" / "baseline"
_DEFAULT_ARTIFACT_DIR = US_MODEL_ARTIFACTS_ROOT / "fundamental" / "lambdamart_baseline"


@dataclass(frozen=True)
class WalkForwardFold:
    """Chronological train/validation/test query windows for one walk-forward fold."""

    fold_id: int
    train_queries: List[str]
    val_queries: List[str]
    test_queries: List[str]
    train_start: str
    train_end: str
    val_start: str
    val_end: str
    test_start: str
    test_end: str


def _json_default(value):
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        return pd.Timestamp(value).isoformat()
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _period_label(value) -> str:
    if pd.isna(value):
        return ""
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        return pd.Timestamp(value).date().isoformat()
    return str(value)


def _load_walk_forward_dataset(args: argparse.Namespace) -> pd.DataFrame:
    data_path = Path(args.data)
    if data_path.exists():
        return _load_frame(data_path)

    split_paths = [Path(args.train), Path(args.val), Path(args.test)]
    missing = [str(path) for path in split_paths if not path.exists()]
    if missing:
        raise FileNotFoundError(
            f"Could not find --data path {data_path}, and fallback split files are missing: {missing}"
        )

    frames = [_load_frame(path) for path in split_paths]
    return pd.concat(frames, ignore_index=True)


def unique_query_periods(
    df: pd.DataFrame,
    query_col: str = "query_id",
    date_col: str = "rebalance_date",
) -> pd.DataFrame:
    """Return one row per query sorted chronologically."""
    if query_col not in df.columns:
        raise ValueError(f"Missing query column: {query_col}")

    if date_col in df.columns:
        periods = (
            df[[query_col, date_col]]
            .drop_duplicates()
            .assign(**{date_col: lambda frame: pd.to_datetime(frame[date_col])})
            .groupby(query_col, as_index=False)[date_col]
            .min()
            .sort_values([date_col, query_col])
            .reset_index(drop=True)
        )
        periods["period"] = periods[date_col]
    else:
        periods = pd.DataFrame({query_col: sorted(df[query_col].dropna().astype(str).unique())})
        periods["period"] = periods[query_col]

    periods[query_col] = periods[query_col].astype(str)
    return periods[[query_col, "period"]]


def build_walk_forward_folds(
    periods: pd.DataFrame,
    query_col: str = "query_id",
    min_train_queries: int = 16,
    val_queries: int = 4,
    test_queries: int = 4,
    step_queries: int = 4,
    purge_queries: int = 0,
    max_folds: int | None = None,
) -> List[WalkForwardFold]:
    """Create expanding-window walk-forward folds from chronological query periods."""
    if min_train_queries < 1:
        raise ValueError("min_train_queries must be at least 1.")
    if val_queries < 1 or test_queries < 1 or step_queries < 1 or purge_queries < 0:
        raise ValueError("val_queries, test_queries, step_queries must be >= 1 and purge_queries >= 0.")

    rows = periods.reset_index(drop=True)
    required = min_train_queries + purge_queries + val_queries + purge_queries + test_queries
    if len(rows) < required:
        raise ValueError(
            "Not enough query periods for walk-forward validation: "
            f"need at least {required}, found {len(rows)}."
        )

    folds: List[WalkForwardFold] = []
    test_start_idx = min_train_queries + purge_queries + val_queries + purge_queries
    fold_id = 1
    while test_start_idx + test_queries <= len(rows):
        val_start_idx = test_start_idx - purge_queries - val_queries
        train_end_idx = val_start_idx - purge_queries
        train_slice = rows.iloc[:train_end_idx]
        val_slice = rows.iloc[val_start_idx:test_start_idx - purge_queries]
        test_slice = rows.iloc[test_start_idx : test_start_idx + test_queries]

        if train_slice.empty or val_slice.empty or test_slice.empty:
            raise ValueError("Fold construction produced an empty train/val/test slice.")

        folds.append(
            WalkForwardFold(
                fold_id=fold_id,
                train_queries=train_slice[query_col].astype(str).tolist(),
                val_queries=val_slice[query_col].astype(str).tolist(),
                test_queries=test_slice[query_col].astype(str).tolist(),
                train_start=_period_label(train_slice["period"].iloc[0]),
                train_end=_period_label(train_slice["period"].iloc[-1]),
                val_start=_period_label(val_slice["period"].iloc[0]),
                val_end=_period_label(val_slice["period"].iloc[-1]),
                test_start=_period_label(test_slice["period"].iloc[0]),
                test_end=_period_label(test_slice["period"].iloc[-1]),
            )
        )
        if max_folds is not None and len(folds) >= max_folds:
            break
        fold_id += 1
        test_start_idx += step_queries

    if not folds:
        raise ValueError("No walk-forward folds could be created with the requested window sizes.")
    return folds


def infer_purge_queries(
    periods: pd.DataFrame,
    label_col: str,
) -> int:
    """
    Infer an embargo gap between train/validation/test windows from label horizon.

    The dataset uses forward-return labels, so adjacent query windows can overlap in
    realized outcomes even when the split is chronological. We approximate the needed
    gap from the median query cadence:
      - 12M labels -> about one year of query periods, minus the boundary period
      - 6M labels  -> about half a year of query periods, minus the boundary period
    """
    if periods.shape[0] < 2 or "period" not in periods.columns:
        return 0

    horizon_months = 6 if label_col.startswith("label_6m_excess") else 12
    period_values = periods["period"]
    if not pd.api.types.is_datetime64_any_dtype(period_values):
        return 0

    deltas = period_values.sort_values().diff().dropna().dt.days
    median_days = float(deltas.median()) if not deltas.empty else 0.0
    if median_days <= 0:
        return 0

    periods_per_year = max(1, int(round(365.25 / median_days)))
    periods_per_horizon = max(1, int(round(periods_per_year * (horizon_months / 12.0))))
    return max(periods_per_horizon - 1, 0)


def _sort_for_ranking(
    df: pd.DataFrame,
    query_order: Sequence[str],
    query_col: str,
    date_col: str,
) -> pd.DataFrame:
    order = {query: idx for idx, query in enumerate(query_order)}
    sorted_df = df.copy()
    sorted_df[query_col] = sorted_df[query_col].astype(str)
    sorted_df["_query_order"] = sorted_df[query_col].map(order)
    sort_cols = ["_query_order"]
    if date_col in sorted_df.columns:
        sort_cols.append(date_col)
    if "ticker" in sorted_df.columns:
        sort_cols.append("ticker")
    sorted_df = sorted_df.sort_values(sort_cols).drop(columns=["_query_order"]).reset_index(drop=True)
    return sorted_df


def _subset_fold(
    df: pd.DataFrame,
    queries: Sequence[str],
    query_col: str,
    date_col: str,
) -> pd.DataFrame:
    query_set = set(str(query) for query in queries)
    subset = df[df[query_col].astype(str).isin(query_set)].copy()
    return _sort_for_ranking(subset, queries, query_col=query_col, date_col=date_col)


def _transform_group(series: pd.Series, mode: str, clip_value: float | None) -> pd.Series:
    values = series.astype(float).replace([np.inf, -np.inf], np.nan)
    if mode == "zscore":
        denom = values.std(ddof=0)
        transformed = values - values.mean()
        if pd.isna(denom) or denom == 0:
            transformed = transformed.where(values.isna(), 0.0)
        else:
            transformed = transformed / denom
    elif mode == "robust_zscore":
        median = values.median()
        mad = (values - median).abs().median()
        denom = mad * 1.4826
        transformed = values - median
        if pd.isna(denom) or denom == 0:
            transformed = transformed.where(values.isna(), 0.0)
        else:
            transformed = transformed / denom
    elif mode == "rank":
        transformed = (values.rank(method="average", pct=True) - 0.5) * 2.0
    else:
        raise ValueError(f"Unsupported cross-sectional preprocessing mode: {mode}")

    if clip_value is not None and clip_value > 0:
        transformed = transformed.clip(lower=-clip_value, upper=clip_value)
    return transformed


def apply_cross_sectional_preprocessing(
    df: pd.DataFrame,
    feature_cols: Iterable[str],
    query_col: str = "query_id",
    mode: str = "none",
    clip_value: float | None = None,
) -> pd.DataFrame:
    """
    Apply Qlib-style cross-sectional feature transforms within each rebalance query.

    The default walk-forward baseline keeps this off. When enabled, each feature
    is transformed only against stocks in the same rebalance period.
    """
    if mode == "none":
        return df
    if mode not in {"zscore", "robust_zscore", "rank"}:
        raise ValueError("mode must be one of: none, zscore, robust_zscore, rank")

    transformed = df.copy()
    usable_features = [feature for feature in feature_cols if feature in transformed.columns]
    for feature in usable_features:
        transformed[feature] = transformed.groupby(query_col, sort=False)[feature].transform(
            lambda series: _transform_group(series, mode=mode, clip_value=clip_value)
        )
    return transformed


def _metric_stability(values: Sequence[float]) -> Dict[str, float]:
    arr = np.asarray([value for value in values if pd.notna(value)], dtype=float)
    if arr.size == 0:
        return {
            "mean": 0.0,
            "std": 0.0,
            "min": 0.0,
            "max": 0.0,
            "positive_fold_rate": 0.0,
            "coefficient_of_variation": 0.0,
        }

    mean = float(arr.mean())
    std = float(arr.std(ddof=1)) if arr.size > 1 else 0.0
    cv = std / abs(mean) if mean != 0 else 0.0
    return {
        "mean": round(mean, 6),
        "std": round(std, 6),
        "min": round(float(arr.min()), 6),
        "max": round(float(arr.max()), 6),
        "positive_fold_rate": round(float((arr > 0).mean()), 6),
        "coefficient_of_variation": round(float(cv), 6),
    }


def aggregate_oos_metrics(fold_rows: Sequence[Dict], metric_names: Sequence[str] = SUMMARY_METRICS) -> Dict:
    """Aggregate out-of-sample test metrics across folds."""
    metric_frame = pd.DataFrame(fold_rows)
    summary = {
        "fold_count": int(len(metric_frame)),
        "average_oos_metrics": {},
        "fold_stability": {},
    }
    for metric in metric_names:
        column = f"test_{metric}"
        if column not in metric_frame.columns:
            continue
        stability = _metric_stability(metric_frame[column].to_numpy(dtype=float))
        summary["average_oos_metrics"][metric] = stability["mean"]
        summary["fold_stability"][metric] = stability

    if "test_rank_ic" in metric_frame.columns:
        rank_ic_values = metric_frame["test_rank_ic"].to_numpy(dtype=float)
        rank_ic_values = rank_ic_values[~np.isnan(rank_ic_values)]
        if rank_ic_values.size:
            std = float(rank_ic_values.std(ddof=1)) if rank_ic_values.size > 1 else 0.0
            mean = float(rank_ic_values.mean())
            icir = mean / std if std > 0 else 0.0
            summary["average_oos_metrics"]["icir"] = round(float(icir), 6)
            summary["average_oos_metrics"]["ic_positive_rate"] = round(float((rank_ic_values > 0).mean()), 6)
    return summary


def parse_label_columns(raw_labels: str) -> List[str]:
    """Parse comma-separated label columns from the CLI."""
    return [label.strip() for label in raw_labels.split(",") if label.strip()]


def resolve_label_experiments(args: argparse.Namespace) -> List[str]:
    """Return the label columns that should be trained in this invocation."""
    if args.label_cols:
        labels = parse_label_columns(args.label_cols)
    elif args.run_label_experiments:
        labels = list(DEFAULT_LABEL_EXPERIMENTS)
    else:
        labels = [args.label_col]

    if not labels:
        raise ValueError("At least one label column must be provided.")
    return list(dict.fromkeys(labels))


def _label_output_dir(parent_output_dir: Path, label_col: str) -> Path:
    """Return the artifact directory for one label experiment."""
    safe_label = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in label_col)
    return parent_output_dir / safe_label


def _label_experiment_row(label_col: str, summary: Dict) -> Dict:
    averages = summary.get("average_oos_metrics", {})
    return {
        "label_col": label_col,
        "fold_count": summary.get("fold_count", 0),
        "output_dir": summary.get("output_dir", ""),
        "rank_ic": averages.get("rank_ic", 0.0),
        "icir": averages.get("icir", 0.0),
        "ic_positive_rate": averages.get("ic_positive_rate", 0.0),
        "ndcg@5": averages.get("ndcg@5", 0.0),
        "top_k_mean_label@5": averages.get("top_k_mean_label@5", 0.0),
        "long_short_spread@5": averages.get("long_short_spread@5", 0.0),
        "ndcg@10": averages.get("ndcg@10", 0.0),
        "long_short_spread@10": averages.get("long_short_spread@10", 0.0),
    }


def run_label_experiments(args: argparse.Namespace) -> Dict:
    """
    Run the walk-forward pipeline for multiple label columns and save a comparison.

    Each label writes a normal walk-forward artifact bundle to
    `<output-dir>/<label_col>/`, while the parent output directory receives
    `label_experiment_summary.csv/json`.
    """
    labels = resolve_label_experiments(args)
    parent_output_dir = Path(args.output_dir)
    parent_output_dir.mkdir(parents=True, exist_ok=True)

    experiment_rows = []
    summaries = {}
    for label_col in labels:
        run_args = copy.copy(args)
        run_args.label_col = label_col
        run_args.output_dir = str(_label_output_dir(parent_output_dir, label_col))
        print(f"Running label experiment: {label_col}")
        summary = run_walk_forward(run_args)
        summaries[label_col] = summary
        experiment_rows.append(_label_experiment_row(label_col, summary))

    summary_frame = pd.DataFrame(experiment_rows)
    summary_frame.to_csv(parent_output_dir / "label_experiment_summary.csv", index=False)
    result = {
        "label_columns": labels,
        "output_dir": str(parent_output_dir),
        "experiments": experiment_rows,
    }
    (parent_output_dir / "label_experiment_summary.json").write_text(
        json.dumps(result, indent=2, default=_json_default),
        encoding="utf-8",
    )
    return result


def _save_fold_artifacts(
    fold_dir: Path,
    model,
    metrics: Dict,
    predictions: Dict[str, pd.DataFrame],
    fold: WalkForwardFold,
    preprocessing: Dict,
) -> None:
    fold_dir.mkdir(parents=True, exist_ok=True)
    model.save_model(fold_dir / "lambdamart_xgb.json")
    (fold_dir / "feature_columns.json").write_text(
        json.dumps(metrics["features"], indent=2),
        encoding="utf-8",
    )
    (fold_dir / "evals_result.json").write_text(
        json.dumps(metrics.get("eval_history", {}), indent=2, default=_json_default),
        encoding="utf-8",
    )
    (fold_dir / "metrics.json").write_text(
        json.dumps(metrics, indent=2, default=_json_default),
        encoding="utf-8",
    )
    (fold_dir / "fold_config.json").write_text(
        json.dumps(
            {
                "fold": asdict(fold),
                "preprocessing": preprocessing,
            },
            indent=2,
            default=_json_default,
        ),
        encoding="utf-8",
    )
    for split_name, frame in predictions.items():
        frame.to_parquet(fold_dir / f"{split_name}_predictions.parquet", index=False)


def run_walk_forward(args: argparse.Namespace) -> Dict:
    full_df = _load_walk_forward_dataset(args)
    full_df = full_df.copy()
    full_df[args.query_col] = full_df[args.query_col].astype(str)
    if args.date_col in full_df.columns:
        full_df[args.date_col] = pd.to_datetime(full_df[args.date_col])

    periods = unique_query_periods(full_df, query_col=args.query_col, date_col=args.date_col)
    purge_queries = (
        infer_purge_queries(periods, args.label_col)
        if args.purge_queries is None
        else args.purge_queries
    )
    folds = build_walk_forward_folds(
        periods,
        query_col=args.query_col,
        min_train_queries=args.min_train_queries,
        val_queries=args.val_queries,
        test_queries=args.test_queries,
        step_queries=args.step_queries,
        purge_queries=purge_queries,
        max_folds=args.max_folds,
    )

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    periods.to_csv(output_dir / "query_periods.csv", index=False)

    preprocessing = {
        "mode": args.cross_sectional_preprocess,
        "clip_value": args.preprocess_clip,
        "note": "Qlib-style per-query transform fitted independently inside each rebalance period.",
    }
    model_params = build_xgb_params(args)
    base_feature_cols = infer_feature_columns(full_df)
    fold_rows = []
    all_test_predictions = []

    for fold in folds:
        train_df = _subset_fold(full_df, fold.train_queries, args.query_col, args.date_col)
        val_df = _subset_fold(full_df, fold.val_queries, args.query_col, args.date_col)
        test_df = _subset_fold(full_df, fold.test_queries, args.query_col, args.date_col)

        if args.cross_sectional_preprocess != "none":
            train_df = apply_cross_sectional_preprocessing(
                train_df,
                base_feature_cols,
                query_col=args.query_col,
                mode=args.cross_sectional_preprocess,
                clip_value=args.preprocess_clip,
            )
            val_df = apply_cross_sectional_preprocessing(
                val_df,
                base_feature_cols,
                query_col=args.query_col,
                mode=args.cross_sectional_preprocess,
                clip_value=args.preprocess_clip,
            )
            test_df = apply_cross_sectional_preprocessing(
                test_df,
                base_feature_cols,
                query_col=args.query_col,
                mode=args.cross_sectional_preprocess,
                clip_value=args.preprocess_clip,
            )

        print(
            f"Fold {fold.fold_id}: train {fold.train_start}..{fold.train_end} "
            f"({len(fold.train_queries)} queries), val {fold.val_start}..{fold.val_end}, "
            f"test {fold.test_start}..{fold.test_end}"
        )
        model, metrics, predictions = train_model(
            train_df=train_df,
            val_df=val_df,
            test_df=test_df,
            label_col=args.label_col,
            query_col=args.query_col,
            num_boost_round=args.num_boost_round,
            early_stopping_rounds=args.early_stopping_rounds,
            params=model_params,
            max_feature_missing_pct=args.max_feature_missing_pct,
            exclude_features=args.exclude_features.split(","),
            relevance_bins=args.relevance_bins,
            verbose_eval=args.verbose_eval if args.verbose_eval > 0 else False,
        )

        fold_dir = output_dir / f"fold_{fold.fold_id:03d}"
        _save_fold_artifacts(fold_dir, model, metrics, predictions, fold, preprocessing)

        test_predictions = predictions["test"].copy()
        test_predictions["walk_forward_fold"] = fold.fold_id
        all_test_predictions.append(test_predictions)

        row = {
            "fold_id": fold.fold_id,
            "train_start": fold.train_start,
            "train_end": fold.train_end,
            "val_start": fold.val_start,
            "val_end": fold.val_end,
            "test_start": fold.test_start,
            "test_end": fold.test_end,
            "train_rows": int(len(train_df)),
            "val_rows": int(len(val_df)),
            "test_rows": int(len(test_df)),
            "train_queries": int(len(fold.train_queries)),
            "val_queries": int(len(fold.val_queries)),
            "test_queries": int(len(fold.test_queries)),
            "feature_count": int(metrics["feature_count"]),
            "best_iteration": int(metrics["best_iteration"]),
            "saved_model_rounds": int(metrics["saved_model_rounds"]),
            "best_score": float(metrics["best_score"]),
        }
        row.update({f"test_{key}": value for key, value in metrics["test"].items()})
        fold_rows.append(row)

    fold_metrics = pd.DataFrame(fold_rows)
    fold_metrics.to_csv(output_dir / "fold_metrics.csv", index=False)
    if all_test_predictions:
        pd.concat(all_test_predictions, ignore_index=True).to_parquet(
            output_dir / "all_test_predictions.parquet",
            index=False,
        )

    summary = aggregate_oos_metrics(fold_rows)
    summary.update(
        {
            "dataset_path": str(Path(args.data)),
            "output_dir": str(output_dir),
            "query_count": int(len(periods)),
            "fold_config": {
                "min_train_queries": args.min_train_queries,
                "val_queries": args.val_queries,
                "test_queries": args.test_queries,
                "step_queries": args.step_queries,
                "purge_queries": purge_queries,
                "max_folds": args.max_folds,
            },
            "training_config": {
                "label_col": args.label_col,
                "query_col": args.query_col,
                "num_boost_round": args.num_boost_round,
                "early_stopping_rounds": args.early_stopping_rounds,
                "max_feature_missing_pct": args.max_feature_missing_pct,
                "relevance_bins": args.relevance_bins,
                "exclude_features": [feature for feature in args.exclude_features.split(",") if feature],
                "model_params": model_params,
            },
            "preprocessing": preprocessing,
        }
    )
    (output_dir / "walk_forward_summary.json").write_text(
        json.dumps(summary, indent=2, default=_json_default),
        encoding="utf-8",
    )
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Train XGBoost LambdaMART with chronological walk-forward validation."
    )
    parser.add_argument("--data", default=str(_DEFAULT_DATA_DIR / "lambdamart_raw_US.parquet"), help="Full dataset parquet path")
    parser.add_argument("--train", default=str(_DEFAULT_DATA_DIR / "lambdamart_train.parquet"), help="Fallback train parquet")
    parser.add_argument("--val", default=str(_DEFAULT_DATA_DIR / "lambdamart_val.parquet"), help="Fallback validation parquet")
    parser.add_argument("--test", default=str(_DEFAULT_DATA_DIR / "lambdamart_test.parquet"), help="Fallback test parquet")
    parser.add_argument("--output-dir", default=str(_DEFAULT_ARTIFACT_DIR / "walk_forward_artifacts"), help="Artifact directory")
    parser.add_argument("--label-col", default="label_12m_excess", help="Continuous forward label column")
    parser.add_argument(
        "--label-cols",
        default="",
        help="Comma-separated label columns for batch walk-forward experiments",
    )
    parser.add_argument(
        "--run-label-experiments",
        action="store_true",
        help=(
            "Run the recommended label experiments: "
            + ", ".join(DEFAULT_LABEL_EXPERIMENTS)
        ),
    )
    parser.add_argument("--query-col", default="query_id", help="Ranking query/group column")
    parser.add_argument("--date-col", default="rebalance_date", help="Chronological period column")
    parser.add_argument("--min-train-queries", type=int, default=16, help="Initial expanding train window size")
    parser.add_argument("--val-queries", type=int, default=4, help="Validation query periods per fold")
    parser.add_argument("--test-queries", type=int, default=4, help="Out-of-sample test query periods per fold")
    parser.add_argument("--step-queries", type=int, default=4, help="Number of query periods to advance each fold")
    parser.add_argument(
        "--purge-queries",
        type=int,
        default=None,
        help="Optional embargo gap between train/val and val/test. Defaults to a label-horizon-derived value.",
    )
    parser.add_argument("--max-folds", type=int, default=None, help="Optional cap on fold count")
    parser.add_argument("--num-boost-round", type=int, default=500, help="Maximum boosting rounds")
    parser.add_argument(
        "--early-stopping-rounds",
        type=int,
        default=50,
        help="Early stopping rounds; use 0 to disable and keep the full fixed round count",
    )
    parser.add_argument(
        "--relevance-bins",
        type=int,
        default=5,
        help="Number of query-local relevance grades created from the continuous label",
    )
    parser.add_argument(
        "--verbose-eval",
        type=int,
        default=25,
        help="Print XGBoost training progress every N rounds. Use 0 to disable.",
    )
    parser.add_argument(
        "--max-feature-missing-pct",
        type=float,
        default=50.0,
        help="Drop features whose fold train-set missingness exceeds this percentage",
    )
    parser.add_argument("--exclude-features", default="", help="Comma-separated feature list to exclude manually")
    parser.add_argument(
        "--cross-sectional-preprocess",
        choices=("none", "zscore", "robust_zscore", "rank"),
        default="robust_zscore",
        help="Optional Qlib-style feature transform within each rebalance query",
    )
    parser.add_argument(
        "--preprocess-clip",
        type=float,
        default=5.0,
        help="Clip zscore/robust_zscore values to +/- this value; set <=0 to disable clipping",
    )
    parser.add_argument("--eta", type=float, default=DEFAULT_PARAMS["eta"], help="XGBoost learning rate")
    parser.add_argument("--max-depth", type=int, default=DEFAULT_PARAMS["max_depth"], help="Maximum tree depth")
    parser.add_argument(
        "--min-child-weight",
        type=float,
        default=DEFAULT_PARAMS["min_child_weight"],
        help="Minimum Hessian weight in a child node",
    )
    parser.add_argument("--gamma", type=float, default=DEFAULT_PARAMS["gamma"], help="Minimum split loss")
    parser.add_argument("--subsample", type=float, default=DEFAULT_PARAMS["subsample"], help="Row subsample ratio")
    parser.add_argument(
        "--colsample-bytree",
        type=float,
        default=DEFAULT_PARAMS["colsample_bytree"],
        help="Feature subsample ratio per tree",
    )
    parser.add_argument("--reg-alpha", type=float, default=DEFAULT_PARAMS["reg_alpha"], help="L1 regularization")
    parser.add_argument("--reg-lambda", type=float, default=DEFAULT_PARAMS["reg_lambda"], help="L2 regularization")
    parser.add_argument(
        "--lambdarank-pair-method",
        choices=("mean", "topk"),
        default=DEFAULT_PARAMS["lambdarank_pair_method"],
        help="XGBoost LambdaMART pair construction strategy",
    )
    parser.add_argument(
        "--lambdarank-num-pair-per-sample",
        type=int,
        default=DEFAULT_PARAMS["lambdarank_num_pair_per_sample"],
        help="Pairs per sample for mean mode, or top-k truncation for topk mode",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_PARAMS["seed"], help="XGBoost random seed")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    if args.preprocess_clip <= 0:
        args.preprocess_clip = None

    labels = resolve_label_experiments(args)
    if len(labels) > 1:
        result = run_label_experiments(args)
        print("Label experiment training complete.")
        print(f"Labels: {', '.join(result['label_columns'])}")
        print(f"Saved comparison to {Path(result['output_dir']) / 'label_experiment_summary.csv'}")
        for row in result["experiments"]:
            print(
                f"{row['label_col']}: "
                f"rank_ic={row['rank_ic']:.6f}, "
                f"icir={row['icir']:.6f}, "
                f"ndcg@5={row['ndcg@5']:.6f}, "
                f"long_short_spread@5={row['long_short_spread@5']:.6f}"
            )
        return

    args.label_col = labels[0]
    summary = run_walk_forward(args)
    averages = summary["average_oos_metrics"]
    print("Walk-forward training complete.")
    print(f"Folds: {summary['fold_count']} | Artifacts: {summary['output_dir']}")
    print(
        "Average OOS: "
        f"ndcg@5={averages.get('ndcg@5', 0.0):.6f}, "
        f"rank_ic={averages.get('rank_ic', 0.0):.6f}, "
        f"top_k_mean_label@5={averages.get('top_k_mean_label@5', 0.0):.6f}, "
        f"long_short_spread@5={averages.get('long_short_spread@5', 0.0):.6f}"
    )
    print(f"Saved fold metrics to {Path(summary['output_dir']) / 'fold_metrics.csv'}")
    print(f"Saved summary to {Path(summary['output_dir']) / 'walk_forward_summary.json'}")


if __name__ == "__main__":
    main()
