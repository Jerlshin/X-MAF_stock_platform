"""Validate LambdaMART dataset format before XGBoost training.

The checks in this module intentionally reuse the same feature inference,
feature filtering, relevance-label conversion, and DMatrix construction used by
the training scripts. If this validator passes, the dataset is structurally
ready for the LambdaMART trainer.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, Iterable

import numpy as np
import pandas as pd

try:
    from investment_research.models.fundamental.lambdamart_common import (
        infer_feature_columns,
        validate_query_integrity,
    )
    from investment_research.models.fundamental.train_lambdamart import (
        DEFAULT_PARAMS,
        _make_dmatrix,
        _select_feature_columns,
    )
    from investment_research.models.fundamental.train_lambdamart_walk_forward import (
        build_walk_forward_folds,
        unique_query_periods,
    )
except ModuleNotFoundError:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from investment_research.models.fundamental.lambdamart_common import (
        infer_feature_columns,
        validate_query_integrity,
    )
    from investment_research.models.fundamental.train_lambdamart import (
        DEFAULT_PARAMS,
        _make_dmatrix,
        _select_feature_columns,
    )
    from investment_research.models.fundamental.train_lambdamart_walk_forward import (
        build_walk_forward_folds,
        unique_query_periods,
    )


REQUIRED_ID_COLUMNS = ("ticker", "market", "sector")
MISSING_TEXT_MARKERS = {"", "none", "null", "nan", "nat", "<na>"}
DEFAULT_LABEL_COLUMNS = (
    "label_12m_excess",
    "label_6m_excess",
    "label_blended_6m12m_excess",
    "label_12m_excess_sector_demeaned",
    "label_blended_6m12m_excess_sector_demeaned",
)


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


def _load_frame(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"Dataset file not found: {path}")
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        frame = pd.read_parquet(path)
    elif suffix in {".csv", ".txt"}:
        frame = pd.read_csv(path)
    else:
        raise ValueError(f"Unsupported dataset format for {path}. Use parquet or csv.")

    frame = frame.copy()
    if "rebalance_date" in frame.columns:
        frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"], errors="coerce")
    return frame


def _load_dataset(args: argparse.Namespace) -> pd.DataFrame:
    paths = [Path(path) for path in args.data]
    frames = []
    for path in paths:
        frame = _load_frame(path)
        frame["_source_file"] = str(path)
        frames.append(frame)
    return pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]


def _failures_from_required_columns(df: pd.DataFrame, args: argparse.Namespace) -> list[str]:
    required = set(REQUIRED_ID_COLUMNS) | {args.query_col, args.label_col}
    if args.date_col:
        required.add(args.date_col)
    return [f"missing required column: {column}" for column in sorted(required - set(df.columns))]


def _critical_columns(args: argparse.Namespace) -> list[str]:
    """Columns whose null values make a row unsafe for LambdaMART training."""
    columns = [args.query_col, args.label_col, *REQUIRED_ID_COLUMNS]
    if args.date_col:
        columns.append(args.date_col)
    return list(dict.fromkeys(columns))


def _normalize_missing_markers(df: pd.DataFrame, columns: Iterable[str]) -> pd.DataFrame:
    """Treat empty strings and common textual null markers as missing values."""
    cleaned = df.copy()
    for column in columns:
        if column not in cleaned.columns:
            continue
        if pd.api.types.is_object_dtype(cleaned[column]) or pd.api.types.is_string_dtype(cleaned[column]):
            text = cleaned[column].astype("string").str.strip()
            cleaned[column] = cleaned[column].where(~text.str.lower().isin(MISSING_TEXT_MARKERS), pd.NA)
    return cleaned


def _sort_training_rows(df: pd.DataFrame, args: argparse.Namespace) -> pd.DataFrame:
    sort_cols = []
    if args.date_col in df.columns:
        sort_cols.append(args.date_col)
    sort_cols.append(args.query_col)
    if "ticker" in df.columns:
        sort_cols.append("ticker")
    return df.sort_values(sort_cols).reset_index(drop=True)


def _sanitize_training_rows(df: pd.DataFrame, args: argparse.Namespace) -> tuple[pd.DataFrame, Dict]:
    """
    Drop rows/groups that can break or distort LambdaMART training.

    Feature NaNs are intentionally preserved because XGBoost handles missing
    feature values natively. This only removes rows with missing critical
    identity/query/label fields, duplicate query-ticker pairs, and undersized
    ranking groups.
    """
    before = len(df)
    cleaned = df.copy()
    if args.date_col in cleaned.columns:
        cleaned[args.date_col] = pd.to_datetime(cleaned[args.date_col], errors="coerce")
    cleaned[args.label_col] = pd.to_numeric(cleaned[args.label_col], errors="coerce")
    cleaned = _normalize_missing_markers(cleaned, _critical_columns(args))

    critical_subset = [column for column in _critical_columns(args) if column in cleaned.columns]
    missing_critical_mask = cleaned[critical_subset].isna().any(axis=1)
    dropped_missing_critical = int(missing_critical_mask.sum())
    cleaned = cleaned.loc[~missing_critical_mask].copy()

    if cleaned.empty:
        return cleaned, {
            "input_rows": int(before),
            "training_rows_after_cleaning": 0,
            "dropped_missing_critical": dropped_missing_critical,
            "dropped_duplicate_query_ticker": 0,
            "dropped_small_query_groups": 0,
            "small_query_groups_removed": {},
        }

    cleaned[args.query_col] = cleaned[args.query_col].astype(str)
    if "ticker" in cleaned.columns:
        duplicate_mask = cleaned.duplicated(subset=[args.query_col, "ticker"], keep="first")
        dropped_duplicates = int(duplicate_mask.sum())
        cleaned = cleaned.loc[~duplicate_mask].copy()
    else:
        dropped_duplicates = 0

    group_sizes = cleaned.groupby(args.query_col, sort=False).size()
    small_groups = group_sizes[group_sizes < args.min_query_size]
    if not small_groups.empty:
        cleaned = cleaned.loc[~cleaned[args.query_col].isin(small_groups.index)].copy()
    dropped_small_groups = int(small_groups.sum()) if not small_groups.empty else 0

    cleaned = _sort_training_rows(cleaned, args)
    return cleaned, {
        "input_rows": int(before),
        "training_rows_after_cleaning": int(len(cleaned)),
        "dropped_total": int(before - len(cleaned)),
        "dropped_missing_critical": dropped_missing_critical,
        "dropped_duplicate_query_ticker": dropped_duplicates,
        "dropped_small_query_groups": dropped_small_groups,
        "small_query_groups_removed": {str(key): int(value) for key, value in small_groups.items()},
        "critical_columns": critical_subset,
        "feature_null_policy": "feature NaNs are preserved; XGBoost handles missing feature values",
    }


def _label_summary(df: pd.DataFrame, label_cols: Iterable[str]) -> Dict:
    summary = {}
    for column in label_cols:
        if column not in df.columns:
            continue
        series = pd.to_numeric(df[column], errors="coerce")
        summary[column] = {
            "non_null_rows": int(series.notna().sum()),
            "nan_pct": float(series.isna().mean() * 100.0),
            "mean": float(series.mean()) if series.notna().any() else None,
            "std": float(series.std()) if series.notna().any() else None,
            "min": float(series.min()) if series.notna().any() else None,
            "max": float(series.max()) if series.notna().any() else None,
        }
    return summary


def _feature_summary(df: pd.DataFrame, feature_cols: list[str]) -> Dict:
    if not feature_cols:
        return {
            "feature_count": 0,
            "nan_pct_top_20": {},
            "constant_features": [],
            "all_nan_features": [],
        }
    missing = (df[feature_cols].isna().mean() * 100.0).sort_values(ascending=False)
    nunique = df[feature_cols].nunique(dropna=True)
    return {
        "feature_count": int(len(feature_cols)),
        "nan_pct_top_20": {key: float(value) for key, value in missing.head(20).items()},
        "constant_features": sorted(nunique[nunique <= 1].index.tolist()),
        "all_nan_features": sorted(df[feature_cols].columns[df[feature_cols].isna().all()].tolist()),
    }


def _date_query_summary(df: pd.DataFrame, query_col: str, date_col: str) -> Dict:
    if date_col not in df.columns:
        return {"available": False}
    query_dates = df[[query_col, date_col]].drop_duplicates()
    dates_per_query = query_dates.groupby(query_col)[date_col].nunique()
    query_per_date = query_dates.groupby(date_col)[query_col].nunique()
    unique_dates = pd.to_datetime(df[date_col], errors="coerce").dropna().sort_values().unique()
    return {
        "available": True,
        "unique_rebalance_dates": int(len(unique_dates)),
        "first_rebalance_date": pd.Timestamp(unique_dates[0]).date().isoformat() if len(unique_dates) else None,
        "last_rebalance_date": pd.Timestamp(unique_dates[-1]).date().isoformat() if len(unique_dates) else None,
        "queries_with_multiple_dates": int((dates_per_query > 1).sum()),
        "dates_with_multiple_queries": int((query_per_date > 1).sum()),
    }


def _filter_training_rows(df: pd.DataFrame, args: argparse.Namespace) -> tuple[pd.DataFrame, Dict]:
    before = len(df)
    filtered = df.dropna(subset=[args.query_col, args.label_col]).copy()
    filtered[args.query_col] = filtered[args.query_col].astype(str)

    if args.date_col in filtered.columns:
        sort_cols = [args.date_col, args.query_col]
    else:
        sort_cols = [args.query_col]
    if "ticker" in filtered.columns:
        sort_cols.append("ticker")
    filtered = filtered.sort_values(sort_cols).reset_index(drop=True)
    return filtered, {
        "input_rows": int(before),
        "training_rows_after_label_query_drop": int(len(filtered)),
        "dropped_missing_label_or_query": int(before - len(filtered)),
    }


def _check_dmatrix(train_df: pd.DataFrame, feature_cols: list[str], args: argparse.Namespace) -> Dict:
    try:
        import xgboost as xgb
    except ImportError:
        return {
            "available": False,
            "passed": False,
            "error": "xgboost is not installed",
        }

    frame = train_df
    if args.max_dmatrix_rows and len(frame) > args.max_dmatrix_rows:
        frame = frame.groupby(args.query_col, group_keys=False, sort=False).head(
            max(1, args.max_dmatrix_rows // max(1, train_df[args.query_col].nunique()))
        )
        if frame.empty:
            frame = train_df.head(args.max_dmatrix_rows)

    dmatrix = _make_dmatrix(
        xgb,
        frame,
        feature_cols,
        label_col=args.label_col,
        query_col=args.query_col,
        relevance_bins=args.relevance_bins,
    )
    group_sizes = frame.groupby(args.query_col, sort=False).size().to_numpy(dtype=int)
    return {
        "available": True,
        "passed": True,
        "rows_checked": int(frame.shape[0]),
        "feature_count": int(len(feature_cols)),
        "group_count": int(group_sizes.shape[0]),
        "group_size_sum": int(group_sizes.sum()),
        "dmatrix_rows": int(dmatrix.num_row()),
        "dmatrix_cols": int(dmatrix.num_col()),
    }


def _smoke_train(train_df: pd.DataFrame, feature_cols: list[str], args: argparse.Namespace) -> Dict:
    if args.train_smoke_rounds <= 0:
        return {"enabled": False}
    try:
        import xgboost as xgb
    except ImportError:
        return {"enabled": True, "passed": False, "error": "xgboost is not installed"}

    if train_df[args.query_col].nunique() < 2:
        return {
            "enabled": True,
            "passed": False,
            "error": "at least two query groups are recommended for smoke training",
        }

    frame = train_df
    if args.max_smoke_rows and len(frame) > args.max_smoke_rows:
        frame = frame.groupby(args.query_col, group_keys=False, sort=False).head(
            max(2, args.max_smoke_rows // max(1, train_df[args.query_col].nunique()))
        )
        if frame.empty:
            frame = train_df.head(args.max_smoke_rows)

    dtrain = _make_dmatrix(
        xgb,
        frame,
        feature_cols,
        label_col=args.label_col,
        query_col=args.query_col,
        relevance_bins=args.relevance_bins,
    )
    params = dict(DEFAULT_PARAMS)
    params["verbosity"] = 0
    model = xgb.train(params=params, dtrain=dtrain, num_boost_round=int(args.train_smoke_rounds))
    return {
        "enabled": True,
        "passed": True,
        "rows_trained": int(frame.shape[0]),
        "rounds": int(model.num_boosted_rounds()),
    }


def _walk_forward_readiness(df: pd.DataFrame, args: argparse.Namespace) -> Dict:
    try:
        periods = unique_query_periods(df, query_col=args.query_col, date_col=args.date_col)
        folds = build_walk_forward_folds(
            periods,
            query_col=args.query_col,
            min_train_queries=args.min_train_queries,
            val_queries=args.val_queries,
            test_queries=args.test_queries,
            step_queries=args.step_queries,
            purge_queries=args.purge_queries,
            max_folds=args.max_folds,
        )
    except Exception as exc:
        return {"passed": False, "error": str(exc)}
    return {
        "passed": True,
        "query_periods": int(periods.shape[0]),
        "fold_count": int(len(folds)),
        "first_fold": folds[0].__dict__,
        "last_fold": folds[-1].__dict__,
    }


def validate_dataset(args: argparse.Namespace) -> tuple[Dict, int]:
    df = _load_dataset(args)
    required_failures = _failures_from_required_columns(df, args)
    failures = list(required_failures)

    report: Dict = {
        "dataset_paths": [str(Path(path)) for path in args.data],
        "label_col": args.label_col,
        "query_col": args.query_col,
        "date_col": args.date_col,
        "raw_shape": {"rows": int(df.shape[0]), "columns": int(df.shape[1])},
        "columns": list(df.columns),
        "required_column_failures": required_failures,
    }
    if failures:
        report["passed"] = False
        return report, 1

    label_cols = list(dict.fromkeys([args.label_col, *DEFAULT_LABEL_COLUMNS]))
    if args.no_auto_clean:
        train_df, row_summary = _filter_training_rows(df, args)
        row_summary["auto_clean_enabled"] = False
    else:
        train_df, row_summary = _sanitize_training_rows(df, args)
        row_summary["auto_clean_enabled"] = True
    report["row_summary"] = row_summary
    if train_df.empty:
        failures.append("no rows remain after cleaning missing critical values and undersized query groups")

    report["date_query_summary"] = _date_query_summary(train_df, args.query_col, args.date_col)
    report["query_integrity"] = validate_query_integrity(train_df, query_col=args.query_col)
    report["label_summary"] = _label_summary(train_df, label_cols)

    inferred_features = infer_feature_columns(train_df)
    report["inferred_feature_summary"] = _feature_summary(train_df, inferred_features)
    if len(inferred_features) < args.min_features:
        failures.append(f"only {len(inferred_features)} inferred features; minimum required is {args.min_features}")

    try:
        feature_cols, feature_drop_summary = _select_feature_columns(
            train_df=train_df,
            max_missing_pct=args.max_feature_missing_pct,
            exclude_features=args.exclude_features.split(","),
        )
        report["selected_feature_summary"] = _feature_summary(train_df, feature_cols)
        report["feature_drop_summary"] = feature_drop_summary
    except Exception as exc:
        feature_cols = []
        failures.append(f"feature selection failed: {exc}")

    query_integrity = report["query_integrity"]
    if query_integrity["duplicate_query_ticker_rows"] > 0:
        failures.append(
            f"duplicate query/ticker rows: {query_integrity['duplicate_query_ticker_rows']}"
        )
    if query_integrity["query_count"] > 0 and query_integrity["min_query_size"] < args.min_query_size:
        failures.append(
            f"minimum query size {query_integrity['min_query_size']} is below {args.min_query_size}"
        )

    label_non_null = int(train_df[args.label_col].notna().sum())
    if label_non_null < args.min_rows:
        failures.append(f"only {label_non_null} labeled rows; minimum required is {args.min_rows}")

    if feature_cols:
        try:
            report["xgboost_dmatrix_check"] = _check_dmatrix(train_df, feature_cols, args)
        except Exception as exc:
            report["xgboost_dmatrix_check"] = {"available": True, "passed": False, "error": str(exc)}
            failures.append(f"XGBoost DMatrix check failed: {exc}")

        smoke = _smoke_train(train_df, feature_cols, args)
        report["xgboost_smoke_train"] = smoke
        if smoke.get("enabled") and not smoke.get("passed"):
            failures.append(f"XGBoost smoke train failed: {smoke.get('error')}")

    if args.check_walk_forward:
        wf = _walk_forward_readiness(train_df, args)
        report["walk_forward_readiness"] = wf
        if not wf.get("passed"):
            failures.append(f"walk-forward readiness failed: {wf.get('error')}")

    if args.write_cleaned_dir:
        report["cleaned_outputs"] = _write_cleaned_outputs(train_df, args)

    report["failures"] = failures
    report["passed"] = not failures
    return report, 0 if report["passed"] else 1


def _write_cleaned_outputs(cleaned_df: pd.DataFrame, args: argparse.Namespace) -> Dict:
    """Write cleaned parquet files, preserving input split boundaries when available."""
    output_dir = Path(args.write_cleaned_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if "_source_file" in cleaned_df.columns:
        grouped = cleaned_df.groupby("_source_file", sort=False)
        source_frames = [(Path(source), frame.copy()) for source, frame in grouped]
    else:
        source_path = Path(args.data[0])
        source_frames = [(source_path, cleaned_df.copy())]

    outputs = {}
    for source_path, frame in source_frames:
        frame = frame.drop(columns=["_source_file"], errors="ignore")
        destination = output_dir / source_path.name
        if destination.resolve() == source_path.resolve():
            destination = output_dir / f"{source_path.stem}_cleaned.parquet"
        frame.to_parquet(destination, index=False)
        outputs[str(source_path)] = {
            "path": str(destination),
            "rows": int(len(frame)),
            "columns": int(frame.shape[1]),
        }
    return outputs


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate a LambdaMART dataset before XGBoost ranking training."
    )
    parser.add_argument(
        "--data",
        nargs="+",
        required=True,
        help="One or more dataset files, usually lambdamart_raw_*.parquet or train/val/test parquet files.",
    )
    parser.add_argument("--label-col", default="label_12m_excess", help="Training label column to validate")
    parser.add_argument("--query-col", default="query_id", help="LambdaMART query/group column")
    parser.add_argument("--date-col", default="rebalance_date", help="Chronological date column")
    parser.add_argument("--output-json", default=None, help="Optional path to save the validation report")
    parser.add_argument("--write-cleaned-dir", default=None,
                        help="Optional directory where cleaned parquet files are written")
    parser.add_argument("--no-auto-clean", action="store_true",
                        help="Validate raw rows without dropping fixable training issues first")
    parser.add_argument("--max-feature-missing-pct", type=float, default=50.0)
    parser.add_argument("--exclude-features", default="", help="Comma-separated features to exclude")
    parser.add_argument("--relevance-bins", type=int, default=5)
    parser.add_argument("--min-rows", type=int, default=100)
    parser.add_argument("--min-features", type=int, default=5)
    parser.add_argument("--min-query-size", type=int, default=2)
    parser.add_argument("--max-dmatrix-rows", type=int, default=0,
                        help="Optional row cap for DMatrix compatibility check; 0 checks all rows")
    parser.add_argument("--train-smoke-rounds", type=int, default=0,
                        help="Optional tiny XGBoost training run to prove trainability")
    parser.add_argument("--max-smoke-rows", type=int, default=5000,
                        help="Row cap for optional smoke training")
    parser.add_argument("--check-walk-forward", action="store_true",
                        help="Check whether requested walk-forward folds can be created")
    parser.add_argument("--min-train-queries", type=int, default=16)
    parser.add_argument("--val-queries", type=int, default=4)
    parser.add_argument("--test-queries", type=int, default=4)
    parser.add_argument("--step-queries", type=int, default=4)
    parser.add_argument("--purge-queries", type=int, default=0)
    parser.add_argument("--max-folds", type=int, default=None)
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    report, exit_code = validate_dataset(args)
    text = json.dumps(report, indent=2, default=_json_default)
    print(text)

    if args.output_json:
        path = Path(args.output_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")

    if exit_code == 0:
        print("\nPASS: dataset is compatible with the LambdaMART training contract.")
    else:
        print("\nFAIL: dataset is not ready for LambdaMART training. See failures above.")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
