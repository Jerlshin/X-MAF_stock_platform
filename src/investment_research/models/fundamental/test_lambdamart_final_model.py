"""Evaluate a saved final LambdaMART model on a prepared test parquet."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, Iterable

import pandas as pd

from investment_research.platform.native_runtime import NATIVE_THREAD_COUNT
from investment_research.platform.paths import US_DATASETS_ROOT, US_MODEL_ARTIFACTS_ROOT

try:
    from investment_research.models.fundamental.lambdamart_metrics import evaluate_ranking_frame
    from investment_research.models.fundamental.train_lambdamart_walk_forward import (
        _json_default,
        apply_cross_sectional_preprocessing,
    )
except ModuleNotFoundError:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from investment_research.models.fundamental.lambdamart_metrics import evaluate_ranking_frame
    from investment_research.models.fundamental.train_lambdamart_walk_forward import (
        _json_default,
        apply_cross_sectional_preprocessing,
    )


_DEFAULT_DATA_DIR = US_DATASETS_ROOT / "lambdamart" / "baseline"
_DEFAULT_ARTIFACT_DIR = US_MODEL_ARTIFACTS_ROOT / "fundamental" / "lambdamart_baseline"
DEFAULT_ARTIFACT_DIR = str(_DEFAULT_ARTIFACT_DIR / "final_model_artifacts")
DEFAULT_TEST_DATA = str(_DEFAULT_DATA_DIR / "lambdamart_test.parquet")
DEFAULT_OUTPUT_DIR = str(Path(DEFAULT_ARTIFACT_DIR) / "test_evaluation")


def _load_json(path: Path) -> Dict:
    if not path.exists():
        raise FileNotFoundError(f"Missing JSON file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _load_test_frame(path: Path, query_col: str, date_col: str) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"Test dataset not found: {path}")

    df = pd.read_parquet(path).copy()
    if query_col not in df.columns:
        raise ValueError(f"Test dataset is missing query column: {query_col}")

    df[query_col] = df[query_col].astype(str)
    if date_col in df.columns:
        df[date_col] = pd.to_datetime(df[date_col])

    sort_cols = []
    if date_col in df.columns:
        sort_cols.append(date_col)
    sort_cols.append(query_col)
    if "ticker" in df.columns:
        sort_cols.append("ticker")
    return df.sort_values(sort_cols).reset_index(drop=True)


def _validate_features(df: pd.DataFrame, feature_cols: Iterable[str]) -> None:
    missing = [feature for feature in feature_cols if feature not in df.columns]
    if missing:
        raise ValueError(f"Test dataset is missing model feature columns: {missing}")


def _score_frame(model_path: Path, df: pd.DataFrame, feature_cols: list[str]) -> pd.DataFrame:
    try:
        import xgboost as xgb
    except ImportError as exc:
        raise RuntimeError("xgboost is required for testing. Install it with `pip install xgboost`.") from exc

    model = xgb.Booster(params={"nthread": NATIVE_THREAD_COUNT})
    model.load_model(model_path)
    dmatrix = xgb.DMatrix(df[feature_cols], feature_names=feature_cols)
    scored = df.copy()
    scored["prediction"] = model.predict(dmatrix)
    return scored


def _top_bottom_summary(scored: pd.DataFrame, label_col: str, date_col: str, k: int) -> Dict:
    if scored.empty or label_col not in scored.columns:
        return {}

    latest_date = scored[date_col].max() if date_col in scored.columns else None
    latest = scored[scored[date_col] == latest_date].copy() if latest_date is not None else scored.copy()
    latest = latest.sort_values("prediction", ascending=False)

    cols = [column for column in ("ticker", "sector", "prediction", label_col) if column in latest.columns]
    top = latest.head(k)
    bottom = latest.tail(k)
    return {
        "latest_period": str(pd.Timestamp(latest_date).date()) if latest_date is not None else None,
        "latest_row_count": int(len(latest)),
        f"top_{k}_mean_label": float(top[label_col].mean()) if not top.empty else 0.0,
        f"bottom_{k}_mean_label": float(bottom[label_col].mean()) if not bottom.empty else 0.0,
        f"long_short_spread@{k}": float(top[label_col].mean() - bottom[label_col].mean())
        if not top.empty and not bottom.empty
        else 0.0,
        f"top_{k}": top[cols].to_dict(orient="records"),
        f"bottom_{k}": bottom[cols].to_dict(orient="records"),
    }


def evaluate_final_model(args: argparse.Namespace) -> Dict:
    artifact_dir = Path(args.artifact_dir)
    manifest = _load_json(artifact_dir / "final_model_manifest.json")
    feature_cols = _load_json(artifact_dir / "feature_columns.json")

    model_path = Path(args.model_path) if args.model_path else Path(manifest["canonical_model_path"])
    label_col = args.label_col or manifest.get("label_col", "label_12m_excess")
    query_col = args.query_col or manifest.get("query_col", "query_id")
    date_col = args.date_col or manifest.get("date_col", "rebalance_date")
    relevance_bins = int(args.relevance_bins)

    df = _load_test_frame(Path(args.test_data), query_col=query_col, date_col=date_col)
    _validate_features(df, feature_cols)

    preprocessing = manifest.get("preprocessing", {})
    preprocess_mode = args.cross_sectional_preprocess or preprocessing.get("mode", "none")
    preprocess_clip = args.preprocess_clip
    if preprocess_clip is None:
        preprocess_clip = preprocessing.get("clip_value")
    if preprocess_mode != "none":
        df = apply_cross_sectional_preprocessing(
            df,
            feature_cols,
            query_col=query_col,
            mode=preprocess_mode,
            clip_value=preprocess_clip,
        )

    scored = _score_frame(model_path, df, feature_cols)
    has_labels = label_col in scored.columns and not scored[label_col].isna().all()
    ranking_metrics = (
        evaluate_ranking_frame(
            scored,
            query_col=query_col,
            label_col=label_col,
            relevance_bins=relevance_bins,
        )
        if has_labels
        else {}
    )
    summary = {
        "artifact_dir": str(artifact_dir),
        "model_path": str(model_path),
        "test_data": str(Path(args.test_data)),
        "row_count": int(len(scored)),
        "query_count": int(scored[query_col].nunique()),
        "date_range": {
            "start": str(scored[date_col].min().date()) if date_col in scored.columns else None,
            "end": str(scored[date_col].max().date()) if date_col in scored.columns else None,
        },
        "label_col": label_col,
        "query_col": query_col,
        "feature_count": int(len(feature_cols)),
        "preprocessing": {
            "mode": preprocess_mode,
            "clip_value": preprocess_clip,
        },
        "metrics": ranking_metrics,
        "latest_period_summary": _top_bottom_summary(scored, label_col, date_col, args.top_k),
        "note": (
            "If this test data overlaps the full-history final training dataset, "
            "these metrics are diagnostic/regression metrics, not fresh out-of-sample evidence."
        ),
    }

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    scored.to_parquet(output_dir / "test_predictions.parquet", index=False)
    (output_dir / "test_metrics.json").write_text(
        json.dumps(summary, indent=2, default=_json_default),
        encoding="utf-8",
    )
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Test a final LambdaMART model on a prepared parquet dataset.")
    parser.add_argument("--artifact-dir", default=DEFAULT_ARTIFACT_DIR, help="Final model artifact directory")
    parser.add_argument("--test-data", default=DEFAULT_TEST_DATA, help="Prepared test parquet path")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR, help="Directory for test metrics and predictions")
    parser.add_argument("--model-path", default="", help="Optional explicit model JSON path")
    parser.add_argument("--label-col", default="", help="Optional label column override")
    parser.add_argument("--query-col", default="", help="Optional query/group column override")
    parser.add_argument("--date-col", default="", help="Optional date column override")
    parser.add_argument("--relevance-bins", type=int, default=5, help="Relevance bins used for NDCG")
    parser.add_argument(
        "--cross-sectional-preprocess",
        choices=("none", "zscore", "robust_zscore", "rank"),
        default="",
        help="Override preprocessing mode; defaults to final model manifest",
    )
    parser.add_argument(
        "--preprocess-clip",
        type=float,
        default=None,
        help="Override preprocessing clip; defaults to final model manifest",
    )
    parser.add_argument("--top-k", type=int, default=5, help="Top/bottom K summary size")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    summary = evaluate_final_model(args)
    metrics = summary.get("metrics", {})
    print("Final LambdaMART test completed.")
    print(f"  rows: {summary['row_count']}")
    print(f"  queries: {summary['query_count']}")
    print(f"  date_range: {summary['date_range']['start']}..{summary['date_range']['end']}")
    if metrics:
        print(f"  rank_ic: {metrics.get('rank_ic')}")
        print(f"  ndcg@5: {metrics.get('ndcg@5')}")
        print(f"  long_short_spread@5: {metrics.get('long_short_spread@5')}")
    print(f"  metrics: {Path(args.output_dir) / 'test_metrics.json'}")
    print(f"  predictions: {Path(args.output_dir) / 'test_predictions.parquet'}")


if __name__ == "__main__":
    main()
