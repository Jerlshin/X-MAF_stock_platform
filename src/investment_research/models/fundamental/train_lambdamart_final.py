"""Final production trainer for the LambdaMART fundamental ranking model."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, Iterable, Tuple

import pandas as pd

from investment_research.platform.paths import US_DATASETS_ROOT, US_MODEL_ARTIFACTS_ROOT
from investment_research.models.fundamental.ownership_promotion import (
    OwnershipPromotionError,
    copy_ownership_promotion_evidence,
    load_ownership_promotion_evidence,
)

try:
    from investment_research.models.fundamental.lambdamart_common import infer_feature_columns
    from investment_research.models.fundamental.lambdamart_metrics import evaluate_ranking_frame
    from investment_research.models.fundamental.train_lambdamart import (
        DEFAULT_PARAMS,
        _make_dmatrix,
        _predict_frame,
        _select_feature_columns,
        build_xgb_params,
    )
    from investment_research.models.fundamental.train_lambdamart_walk_forward import (
        _json_default,
        apply_cross_sectional_preprocessing,
    )
except ModuleNotFoundError:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from investment_research.models.fundamental.lambdamart_common import infer_feature_columns
    from investment_research.models.fundamental.lambdamart_metrics import evaluate_ranking_frame
    from investment_research.models.fundamental.train_lambdamart import (
        DEFAULT_PARAMS,
        _make_dmatrix,
        _predict_frame,
        _select_feature_columns,
        build_xgb_params,
    )
    from investment_research.models.fundamental.train_lambdamart_walk_forward import (
        _json_default,
        apply_cross_sectional_preprocessing,
    )


_DEFAULT_DATA_DIR = US_DATASETS_ROOT / "lambdamart" / "baseline"
_DEFAULT_ARTIFACT_DIR = US_MODEL_ARTIFACTS_ROOT / "fundamental" / "lambdamart_baseline"
DEFAULT_DATA_PATH = str(_DEFAULT_DATA_DIR / "lambdamart_raw_US.parquet")
DEFAULT_OUTPUT_DIR = str(_DEFAULT_ARTIFACT_DIR / "final_model_artifacts")
DEFAULT_WALK_FORWARD_SUMMARY = str(
    _DEFAULT_ARTIFACT_DIR / "walk_forward_artifacts" / "walk_forward_summary.json"
)
DEFAULT_MODEL_VERSION = "lambdamart_v1.0_rounds32"
DEFAULT_FIXED_ROUNDS = 32


def _load_final_dataset(path: Path, label_col: str, query_col: str, date_col: str) -> pd.DataFrame:
    """Load, validate, and chronologically sort the full labeled training panel."""
    if not path.exists():
        raise FileNotFoundError(f"Dataset not found: {path}")

    df = pd.read_parquet(path).copy()
    required = {label_col, query_col}
    missing = sorted(required - set(df.columns))
    if missing:
        raise ValueError(f"Dataset is missing required columns: {missing}")

    if date_col in df.columns:
        df[date_col] = pd.to_datetime(df[date_col])

    before = len(df)
    df = df.dropna(subset=[label_col, query_col]).copy()
    if df.empty:
        raise ValueError(f"No rows remain after dropping missing {label_col}/{query_col} values.")

    df[query_col] = df[query_col].astype(str)
    sort_cols = []
    if date_col in df.columns:
        sort_cols.append(date_col)
    sort_cols.append(query_col)
    if "ticker" in df.columns:
        sort_cols.append("ticker")
    df = df.sort_values(sort_cols).reset_index(drop=True)
    df.attrs["dropped_missing_label_or_query_rows"] = before - len(df)
    return df


def _copy_walk_forward_summary(source: Path, output_dir: Path) -> Dict | None:
    """Copy the selected walk-forward summary into the final artifact directory."""
    if not source.exists():
        return None

    summary = json.loads(source.read_text(encoding="utf-8"))
    destination = output_dir / "walk_forward_summary_source.json"
    destination.write_text(json.dumps(summary, indent=2, default=_json_default), encoding="utf-8")
    return summary


def _feature_missing_pct(df: pd.DataFrame, feature_cols: Iterable[str]) -> Dict[str, float]:
    features = [feature for feature in feature_cols if feature in df.columns]
    if not features:
        return {}
    missing = (df[features].isna().mean() * 100).round(6)
    return {feature: float(value) for feature, value in missing.items()}


def train_final_model(
    train_df: pd.DataFrame,
    label_col: str = "label_12m_excess",
    query_col: str = "query_id",
    num_boost_round: int = DEFAULT_FIXED_ROUNDS,
    params: Dict | None = None,
    max_feature_missing_pct: float = 50.0,
    exclude_features: Iterable[str] = (),
    relevance_bins: int = 5,
    verbose_eval: int | bool = 10,
) -> Tuple[object, Dict, pd.DataFrame]:
    """Train one fixed-round LambdaMART model on all available labeled history."""
    try:
        import xgboost as xgb
    except ImportError as exc:
        raise RuntimeError("xgboost is required for training. Install it with `pip install xgboost`.") from exc

    if num_boost_round < 1:
        raise ValueError("num_boost_round must be at least 1.")

    feature_cols, feature_drop_summary = _select_feature_columns(
        train_df=train_df,
        max_missing_pct=max_feature_missing_pct,
        exclude_features=exclude_features,
    )
    params = dict(DEFAULT_PARAMS if params is None else params)

    dtrain = _make_dmatrix(
        xgb,
        train_df,
        feature_cols,
        label_col=label_col,
        query_col=query_col,
        relevance_bins=relevance_bins,
    )
    evals_result = {}
    model = xgb.train(
        params=params,
        dtrain=dtrain,
        num_boost_round=int(num_boost_round),
        evals=[(dtrain, "train")],
        evals_result=evals_result,
        verbose_eval=verbose_eval,
    )

    predictions = _predict_frame(xgb, model, train_df, feature_cols)
    metrics = {
        "artifact_type": "final_full_history_model",
        "feature_count": len(feature_cols),
        "features": feature_cols,
        "feature_drop_summary": feature_drop_summary,
        "feature_missing_pct": _feature_missing_pct(train_df, feature_cols),
        "model_params": params,
        "training_label": {
            "source_column": label_col,
            "xgboost_label_type": "query_local_integer_relevance_grade",
            "relevance_bins": relevance_bins,
        },
        "early_stopping_enabled": False,
        "model_selection_rule": "fixed_round_count_from_walk_forward",
        "rounds_requested": int(num_boost_round),
        "rounds_trained": int(model.num_boosted_rounds()),
        "saved_model_rounds": int(model.num_boosted_rounds()),
        "eval_history": evals_result,
        "in_sample": evaluate_ranking_frame(
            predictions,
            query_col=query_col,
            label_col=label_col,
            relevance_bins=relevance_bins,
        ),
    }
    return model, metrics, predictions


def _build_manifest(args: argparse.Namespace, metrics: Dict, summary: Dict | None, row_count: int) -> Dict:
    selected_walk_forward = {}
    if summary:
        selected_walk_forward = {
            "source_path": str(Path(args.walk_forward_summary)),
            "average_oos_metrics": summary.get("average_oos_metrics", {}),
            "fold_count": summary.get("fold_count"),
            "training_config": summary.get("training_config", {}),
            "preprocessing": summary.get("preprocessing", {}),
        }

    return {
        "artifact_type": "final_full_history_lambdamart",
        "model_version": args.model_version,
        "dataset_path": str(Path(args.data)),
        "row_count": int(row_count),
        "label_col": args.label_col,
        "query_col": args.query_col,
        "date_col": args.date_col,
        "fixed_rounds": int(args.num_boost_round),
        "early_stopping_enabled": False,
        "selected_from_walk_forward": selected_walk_forward,
        "preprocessing": {
            "mode": args.cross_sectional_preprocess,
            "clip_value": args.preprocess_clip,
            "note": "Per-query transform applied independently inside each rebalance period before final fitting.",
        },
        "feature_count": metrics["feature_count"],
        "feature_drop_summary": metrics["feature_drop_summary"],
        "model_params": metrics["model_params"],
    }


def run_final_training(args: argparse.Namespace) -> Dict:
    """Run final full-history training and save the production artifact bundle."""
    full_df = _load_final_dataset(
        Path(args.data),
        label_col=args.label_col,
        query_col=args.query_col,
        date_col=args.date_col,
    )
    base_feature_cols = infer_feature_columns(full_df)
    if args.cross_sectional_preprocess != "none":
        full_df = apply_cross_sectional_preprocessing(
            full_df,
            base_feature_cols,
            query_col=args.query_col,
            mode=args.cross_sectional_preprocess,
            clip_value=args.preprocess_clip,
        )

    # Fail before expensive fitting when ownership would enter the saved model
    # without a passed Phase 6 PIT-history/walk-forward decision.
    selected_feature_cols, _ = _select_feature_columns(
        train_df=full_df,
        max_missing_pct=args.max_feature_missing_pct,
        exclude_features=args.exclude_features.split(","),
    )
    selected_ownership_features = [
        feature
        for feature in selected_feature_cols
        if feature.startswith("ownership_")
    ]
    promotion_evidence_source = getattr(args, "ownership_promotion_evidence", None)
    training_market = getattr(args, "market", "US")
    if selected_ownership_features:
        if not promotion_evidence_source:
            raise OwnershipPromotionError(
                "Final model selects ownership features but no passed "
                "--ownership-promotion-evidence was supplied"
            )
        promotion_evidence = load_ownership_promotion_evidence(
            promotion_evidence_source,
            expected_market=training_market,
            require_passed=True,
        )
        unapproved = sorted(
            set(selected_ownership_features)
            - set(promotion_evidence.get("ownership_feature_columns") or ())
        )
        if unapproved:
            raise OwnershipPromotionError(
                f"Final model selects ownership features not approved by evidence: {unapproved}"
            )
    elif promotion_evidence_source:
        raise OwnershipPromotionError(
            "Ownership promotion evidence was supplied, but final feature selection "
            "contains no ownership features"
        )

    params = build_xgb_params(args)
    model, metrics, predictions = train_final_model(
        train_df=full_df,
        label_col=args.label_col,
        query_col=args.query_col,
        num_boost_round=args.num_boost_round,
        params=params,
        max_feature_missing_pct=args.max_feature_missing_pct,
        exclude_features=args.exclude_features.split(","),
        relevance_bins=args.relevance_bins,
        verbose_eval=args.verbose_eval if args.verbose_eval > 0 else False,
    )

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    model_filename = f"{args.model_version}.json"
    versioned_model_path = output_dir / model_filename
    model.save_model(versioned_model_path)
    model.save_model(output_dir / "lambdamart_xgb.json")

    (output_dir / "feature_columns.json").write_text(
        json.dumps(metrics["features"], indent=2),
        encoding="utf-8",
    )
    (output_dir / "training_metrics.json").write_text(
        json.dumps(metrics, indent=2, default=_json_default),
        encoding="utf-8",
    )
    if args.save_predictions:
        predictions.to_parquet(output_dir / "in_sample_predictions.parquet", index=False)

    walk_forward_summary = _copy_walk_forward_summary(Path(args.walk_forward_summary), output_dir)
    manifest = _build_manifest(args, metrics, walk_forward_summary, row_count=len(full_df))
    manifest["model_path"] = str(versioned_model_path)
    manifest["canonical_model_path"] = str(output_dir / "lambdamart_xgb.json")
    manifest["feature_columns_path"] = str(output_dir / "feature_columns.json")
    manifest["training_metrics_path"] = str(output_dir / "training_metrics.json")
    if selected_ownership_features:
        evidence_path = copy_ownership_promotion_evidence(
            promotion_evidence_source,
            output_dir,
            feature_columns=metrics["features"],
            expected_market=training_market,
        )
        manifest["ownership_promotion_evidence_path"] = str(evidence_path)
    if args.save_predictions:
        manifest["in_sample_predictions_path"] = str(output_dir / "in_sample_predictions.parquet")
    (output_dir / "final_model_manifest.json").write_text(
        json.dumps(manifest, indent=2, default=_json_default),
        encoding="utf-8",
    )
    return manifest


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Train the final fixed-round XGBoost LambdaMART model on all labeled history."
    )
    parser.add_argument("--data", default=DEFAULT_DATA_PATH, help="Full labeled LambdaMART parquet path")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR, help="Directory for final model artifacts")
    parser.add_argument(
        "--walk-forward-summary",
        default=DEFAULT_WALK_FORWARD_SUMMARY,
        help="Walk-forward summary JSON used to justify the fixed production settings",
    )
    parser.add_argument("--model-version", default=DEFAULT_MODEL_VERSION, help="Version stem for the saved model JSON")
    parser.add_argument(
        "--market",
        choices=("US", "IN", "INDIA"),
        default="US",
        help="Market used to validate any ownership promotion evidence",
    )
    parser.add_argument(
        "--ownership-promotion-evidence",
        default="",
        help="Passed Phase 6 evidence JSON; mandatory when ownership features are selected",
    )
    parser.add_argument("--label-col", default="label_12m_excess", help="Continuous forward label column")
    parser.add_argument(
        "--query-col",
        default="query_id",
        help="Ranking query/group column. Keep query_id until sector-query grouping is revalidated.",
    )
    parser.add_argument("--date-col", default="rebalance_date", help="Chronological date column")
    parser.add_argument(
        "--num-boost-round",
        type=int,
        default=DEFAULT_FIXED_ROUNDS,
        help="Fixed boosting rounds selected from the walk-forward best-iteration distribution",
    )
    parser.add_argument(
        "--relevance-bins",
        type=int,
        default=5,
        help="Number of query-local relevance grades created from the continuous label",
    )
    parser.add_argument(
        "--max-feature-missing-pct",
        type=float,
        default=50.0,
        help="Drop features whose full-history missingness exceeds this percentage",
    )
    parser.add_argument("--exclude-features", default="", help="Comma-separated feature list to exclude manually")
    parser.add_argument(
        "--cross-sectional-preprocess",
        choices=("none", "zscore", "robust_zscore", "rank"),
        default="robust_zscore",
        help="Qlib-style feature transform within each final-training query",
    )
    parser.add_argument(
        "--preprocess-clip",
        type=float,
        default=5.0,
        help="Clip zscore/robust_zscore values to +/- this value; set <=0 to disable clipping",
    )
    parser.add_argument(
        "--save-predictions",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Save in-sample predictions for diagnostics",
    )
    parser.add_argument(
        "--verbose-eval",
        type=int,
        default=10,
        help="Print XGBoost training progress every N rounds. Use 0 to disable.",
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
    manifest = run_final_training(args)
    print("Final LambdaMART training completed.")
    print(f"  model: {manifest['model_path']}")
    print(f"  features: {manifest['feature_count']}")
    print(f"  fixed_rounds: {manifest['fixed_rounds']}")
    print(f"  manifest: {Path(args.output_dir) / 'final_model_manifest.json'}")


if __name__ == "__main__":
    main()
