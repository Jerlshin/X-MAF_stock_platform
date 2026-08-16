"""EDA and anomaly checks for LambdaMART datasets before training."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, Iterable, List

import numpy as np
import pandas as pd

from investment_research.platform.paths import REPORT_ARTIFACTS_ROOT, US_DATASETS_ROOT

from investment_research.models.fundamental.lambdamart_common import (
    infer_feature_columns,
    validate_query_integrity,
)

_DEFAULT_DATA_DIR = US_DATASETS_ROOT / "lambdamart" / "baseline"


def _load_frame(path: Path) -> pd.DataFrame:
    df = pd.read_parquet(path).copy()
    if "rebalance_date" in df.columns:
        df["rebalance_date"] = pd.to_datetime(df["rebalance_date"])
    return df


def _psi(train_series: pd.Series, other_series: pd.Series, buckets: int = 10) -> float:
    train = train_series.replace([np.inf, -np.inf], np.nan).dropna()
    other = other_series.replace([np.inf, -np.inf], np.nan).dropna()
    if train.empty or other.empty:
        return 0.0

    quantiles = np.unique(np.nanquantile(train, np.linspace(0, 1, buckets + 1)))
    if quantiles.size <= 2:
        return 0.0

    train_bins = pd.cut(train, bins=quantiles, include_lowest=True, duplicates="drop")
    other_bins = pd.cut(other, bins=quantiles, include_lowest=True, duplicates="drop")

    train_dist = train_bins.value_counts(normalize=True, sort=False).sort_index()
    other_dist = other_bins.value_counts(normalize=True, sort=False).sort_index()
    aligned = train_dist.index.union(other_dist.index)
    train_dist = train_dist.reindex(aligned, fill_value=1e-6)
    other_dist = other_dist.reindex(aligned, fill_value=1e-6)
    train_dist = train_dist.clip(lower=1e-6)
    other_dist = other_dist.clip(lower=1e-6)
    train_dist = train_dist / train_dist.sum()
    other_dist = other_dist / other_dist.sum()
    return float(((train_dist - other_dist) * np.log(train_dist / other_dist)).sum())


def summarize_frame(df: pd.DataFrame, name: str, feature_cols: Iterable[str]) -> Dict:
    numeric = df.select_dtypes(include=["number"]).columns.tolist()
    feature_cols = list(feature_cols)
    missing_pct = (df[feature_cols].isna().mean() * 100).round(2).to_dict() if feature_cols else {}
    inf_counts = {
        column: int(np.isinf(df[column].to_numpy(dtype=float)).sum())
        for column in numeric
    }
    constant_features = [
        column for column in feature_cols
        if df[column].dropna().nunique() <= 1
    ]

    return {
        "name": name,
        "rows": int(df.shape[0]),
        "columns": int(df.shape[1]),
        "feature_count": len(feature_cols),
        "duplicate_rows": int(df.duplicated().sum()),
        "missing_label_pct": round(float(df["label_12m_excess"].isna().mean() * 100), 2)
        if "label_12m_excess" in df.columns
        else 0.0,
        "constant_features": constant_features,
        "top_missing_features": dict(sorted(missing_pct.items(), key=lambda item: item[1], reverse=True)[:10]),
        "infinite_value_columns": {key: value for key, value in inf_counts.items() if value > 0},
        "query_integrity": validate_query_integrity(df),
    }


def feature_quality_table(df: pd.DataFrame, feature_cols: Iterable[str]) -> pd.DataFrame:
    rows: List[Dict] = []
    for column in feature_cols:
        series = df[column].replace([np.inf, -np.inf], np.nan)
        non_null = series.dropna()
        q1 = float(non_null.quantile(0.25)) if not non_null.empty else np.nan
        q3 = float(non_null.quantile(0.75)) if not non_null.empty else np.nan
        iqr = q3 - q1 if pd.notna(q1) and pd.notna(q3) else np.nan
        lower = q1 - 1.5 * iqr if pd.notna(iqr) else np.nan
        upper = q3 + 1.5 * iqr if pd.notna(iqr) else np.nan
        if pd.notna(lower) and pd.notna(upper):
            outlier_mask = (non_null < lower) | (non_null > upper)
            outlier_pct = float(outlier_mask.mean() * 100)
        else:
            outlier_pct = 0.0

        rows.append(
            {
                "feature": column,
                "missing_pct": round(float(series.isna().mean() * 100), 2),
                "unique_non_null": int(non_null.nunique()),
                "mean": float(non_null.mean()) if not non_null.empty else np.nan,
                "std": float(non_null.std()) if not non_null.empty else np.nan,
                "min": float(non_null.min()) if not non_null.empty else np.nan,
                "p01": float(non_null.quantile(0.01)) if not non_null.empty else np.nan,
                "median": float(non_null.median()) if not non_null.empty else np.nan,
                "p99": float(non_null.quantile(0.99)) if not non_null.empty else np.nan,
                "max": float(non_null.max()) if not non_null.empty else np.nan,
                "iqr_outlier_pct": round(outlier_pct, 2),
                "constant": bool(non_null.nunique() <= 1),
            }
        )
    return pd.DataFrame(rows).sort_values(["missing_pct", "iqr_outlier_pct"], ascending=[False, False])


def drift_table(train_df: pd.DataFrame, other_frames: Dict[str, pd.DataFrame], feature_cols: Iterable[str]) -> pd.DataFrame:
    rows = []
    for feature in feature_cols:
        train_series = train_df[feature]
        for name, other_df in other_frames.items():
            rows.append(
                {
                    "feature": feature,
                    "split": name,
                    "psi": round(_psi(train_series, other_df[feature]), 6),
                    "train_mean": float(train_series.mean()) if train_series.notna().any() else np.nan,
                    "other_mean": float(other_df[feature].mean()) if other_df[feature].notna().any() else np.nan,
                }
            )
    return pd.DataFrame(rows).sort_values("psi", ascending=False)


def build_recommendations(feature_table: pd.DataFrame, drift_df: pd.DataFrame) -> List[str]:
    recommendations: List[str] = []
    for _, row in feature_table.iterrows():
        feature = row["feature"]
        if row["constant"]:
            recommendations.append(f"Drop `{feature}` because it is constant or nearly constant.")
        elif row["missing_pct"] >= 60.0:
            recommendations.append(f"Review `{feature}` because more than 60% of values are missing.")
        elif row["iqr_outlier_pct"] >= 15.0:
            recommendations.append(f"Review `{feature}` because IQR-based outliers exceed 15% of rows.")

    severe_drift = drift_df[drift_df["psi"] >= 0.25]
    for _, row in severe_drift.head(10).iterrows():
        recommendations.append(
            f"Investigate drift in `{row['feature']}` for `{row['split']}` because PSI is {row['psi']:.3f}."
        )

    if not recommendations:
        recommendations.append("No severe anomalies were detected by the automated checks.")
    return recommendations


def split_summary_table(summary: Dict) -> pd.DataFrame:
    """Flatten per-split EDA summary metrics into a CSV-friendly table."""
    rows: List[Dict] = []
    for split_name in ("train", "val", "test"):
        split = summary.get(split_name, {})
        integrity = split.get("query_integrity", {})
        rows.append(
            {
                "split": split_name,
                "rows": split.get("rows", 0),
                "columns": split.get("columns", 0),
                "feature_count": split.get("feature_count", 0),
                "duplicate_rows": split.get("duplicate_rows", 0),
                "missing_label_pct": split.get("missing_label_pct", 0.0),
                "constant_feature_count": len(split.get("constant_features", [])),
                "infinite_value_column_count": len(split.get("infinite_value_columns", {})),
                "query_count": integrity.get("query_count", 0),
                "min_query_size": integrity.get("min_query_size", 0),
                "median_query_size": integrity.get("median_query_size", 0.0),
                "max_query_size": integrity.get("max_query_size", 0),
                "singleton_queries": integrity.get("singleton_queries", 0),
                "duplicate_query_ticker_rows": integrity.get("duplicate_query_ticker_rows", 0),
            }
        )
    return pd.DataFrame(rows)


def recommendations_table(recommendations: Iterable[str]) -> pd.DataFrame:
    """Return recommendations in a simple CSV-friendly shape."""
    return pd.DataFrame(
        [
            {"rank": rank, "recommendation": recommendation}
            for rank, recommendation in enumerate(recommendations, start=1)
        ]
    )


def run_lambdamart_eda(
    train_path: str | Path,
    val_path: str | Path,
    test_path: str | Path,
    output_dir: str | Path,
) -> Dict[str, str]:
    """
    Run EDA for LambdaMART train/val/test parquet files.

    Writes:
      - eda_summary.json
      - split_summary.csv
      - feature_quality.csv
      - distribution_shift.csv
      - recommendations.csv
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    train_df = _load_frame(Path(train_path))
    val_df = _load_frame(Path(val_path))
    test_df = _load_frame(Path(test_path))

    feature_cols = infer_feature_columns(train_df)
    feature_table = feature_quality_table(train_df, feature_cols)
    drift_df = drift_table(train_df, {"val": val_df, "test": test_df}, feature_cols)

    summary = {
        "train": summarize_frame(train_df, "train", feature_cols),
        "val": summarize_frame(val_df, "val", feature_cols),
        "test": summarize_frame(test_df, "test", feature_cols),
        "recommendations": build_recommendations(feature_table, drift_df),
    }

    paths = {
        "summary_json": str(output_dir / "eda_summary.json"),
        "split_summary_csv": str(output_dir / "split_summary.csv"),
        "feature_quality_csv": str(output_dir / "feature_quality.csv"),
        "distribution_shift_csv": str(output_dir / "distribution_shift.csv"),
        "recommendations_csv": str(output_dir / "recommendations.csv"),
    }

    Path(paths["summary_json"]).write_text(
        json.dumps(summary, indent=2),
        encoding="utf-8",
    )
    split_summary_table(summary).to_csv(paths["split_summary_csv"], index=False)
    feature_table.to_csv(paths["feature_quality_csv"], index=False)
    drift_df.to_csv(paths["distribution_shift_csv"], index=False)
    recommendations_table(summary["recommendations"]).to_csv(
        paths["recommendations_csv"],
        index=False,
    )

    return paths


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run EDA and anomaly checks on LambdaMART parquet datasets.")
    parser.add_argument("--train", default=str(_DEFAULT_DATA_DIR / "lambdamart_train.parquet"), help="Training parquet path")
    parser.add_argument("--val", default=str(_DEFAULT_DATA_DIR / "lambdamart_val.parquet"), help="Validation parquet path")
    parser.add_argument("--test", default=str(_DEFAULT_DATA_DIR / "lambdamart_test.parquet"), help="Test parquet path")
    parser.add_argument("--output-dir", default=str(REPORT_ARTIFACTS_ROOT / "us_lambdamart_eda"), help="Directory for EDA artifacts")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    paths = run_lambdamart_eda(
        train_path=args.train,
        val_path=args.val,
        test_path=args.test,
        output_dir=args.output_dir,
    )

    print(f"Saved EDA summary to {paths['summary_json']}")
    print(f"Saved split summary table to {paths['split_summary_csv']}")
    print(f"Saved feature quality table to {paths['feature_quality_csv']}")
    print(f"Saved drift table to {paths['distribution_shift_csv']}")
    print(f"Saved recommendations table to {paths['recommendations_csv']}")


if __name__ == "__main__":
    main()
