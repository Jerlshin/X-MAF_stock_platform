"""CLI trainer for the US LambdaMART ranking dataset."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, Iterable, Tuple

import numpy as np
import pandas as pd

from investment_research.platform.paths import US_DATASETS_ROOT, US_MODEL_ARTIFACTS_ROOT

try:
    from investment_research.models.fundamental.lambdamart_common import (
        infer_feature_columns,
        make_query_relevance_labels,
        query_group_sizes,
    )
    from investment_research.models.fundamental.lambdamart_metrics import evaluate_ranking_frame
except ModuleNotFoundError:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from investment_research.models.fundamental.lambdamart_common import (
        infer_feature_columns,
        make_query_relevance_labels,
        query_group_sizes,
    )
    from investment_research.models.fundamental.lambdamart_metrics import evaluate_ranking_frame


DEFAULT_PARAMS = {
    "objective": "rank:ndcg",
    # XGBoost early stopping watches the last metric on the last eval set.
    # Keep NDCG@5 last because the agent cares most about the top few ranked names.
    "eval_metric": ["ndcg@3", "ndcg@10", "ndcg@5"],
    # The financial panel is noisy and query count is modest, so use a
    # conservative tree shape by default and let early stopping add capacity.
    "eta": 0.03,
    "max_depth": 4,
    "min_child_weight": 10,
    "gamma": 0.0,
    "subsample": 0.80,
    "colsample_bytree": 0.80,
    "reg_alpha": 0.1,
    "reg_lambda": 2.0,
    "lambdarank_pair_method": "topk",
    "lambdarank_num_pair_per_sample": 8,
    "tree_method": "hist",
    "seed": 42,
}

_DEFAULT_DATA_DIR = US_DATASETS_ROOT / "lambdamart" / "baseline"
_DEFAULT_ARTIFACT_DIR = US_MODEL_ARTIFACTS_ROOT / "fundamental" / "lambdamart_baseline"


def _load_frame(path: Path) -> pd.DataFrame:
    df = pd.read_parquet(path)
    df = df.copy()
    if "rebalance_date" in df.columns:
        df["rebalance_date"] = pd.to_datetime(df["rebalance_date"])
    return df


def _make_relevance_labels(
    df: pd.DataFrame,
    label_col: str,
    query_col: str,
    relevance_bins: int,
) -> np.ndarray:
    """
    Convert continuous forward-return labels into integer relevance grades.

    Recent XGBoost versions require non-negative integer labels for rank:ndcg.
    We keep the original continuous label for offline financial metrics, but
    train LambdaMART on query-local ordinal grades.
    """
    if relevance_bins < 2:
        raise ValueError("relevance_bins must be at least 2.")

    relevance = pd.Series(index=df.index, dtype="float64")
    for _, group in df.groupby(query_col, sort=False):
        relevance.loc[group.index] = make_query_relevance_labels(
            group[label_col],
            relevance_bins=relevance_bins,
        )

    return relevance.to_numpy(dtype=np.float32)


def _make_dmatrix(
    xgb,
    df: pd.DataFrame,
    feature_cols: Iterable[str],
    label_col: str,
    query_col: str,
    relevance_bins: int,
):
    dmatrix = xgb.DMatrix(
        df[list(feature_cols)],
        label=_make_relevance_labels(df, label_col, query_col, relevance_bins),
        feature_names=list(feature_cols),
    )
    dmatrix.set_group(query_group_sizes(df, query_col=query_col).to_numpy(dtype=int))
    return dmatrix


def _predict_frame(xgb, model, df: pd.DataFrame, feature_cols: Iterable[str]) -> pd.DataFrame:
    scored = df.copy()
    dmatrix = xgb.DMatrix(df[list(feature_cols)], feature_names=list(feature_cols))
    scored["prediction"] = model.predict(dmatrix)
    return scored


def _select_feature_columns(
    train_df: pd.DataFrame,
    max_missing_pct: float,
    exclude_features: Iterable[str],
) -> Tuple[list, Dict[str, list]]:
    inferred = infer_feature_columns(train_df)
    excluded = {feature.strip() for feature in exclude_features if feature.strip()}
    missing_pct = train_df[inferred].isna().mean() * 100 if inferred else pd.Series(dtype=float)

    kept = []
    dropped_for_missing = []
    dropped_for_manual_exclusion = []
    for feature in inferred:
        if feature in excluded:
            dropped_for_manual_exclusion.append(feature)
            continue
        if float(missing_pct.get(feature, 0.0)) > max_missing_pct:
            dropped_for_missing.append(feature)
            continue
        kept.append(feature)

    if not kept:
        raise ValueError("No usable feature columns remain after applying exclusions.")

    return kept, {
        "dropped_for_missingness": dropped_for_missing,
        "dropped_for_manual_exclusion": dropped_for_manual_exclusion,
    }


def build_xgb_params(args: argparse.Namespace) -> Dict:
    """Build XGBoost params from CLI overrides while preserving ranking defaults."""
    params = dict(DEFAULT_PARAMS)
    params.update(
        {
            "eta": args.eta,
            "max_depth": args.max_depth,
            "min_child_weight": args.min_child_weight,
            "gamma": args.gamma,
            "subsample": args.subsample,
            "colsample_bytree": args.colsample_bytree,
            "reg_alpha": args.reg_alpha,
            "reg_lambda": args.reg_lambda,
            "lambdarank_pair_method": args.lambdarank_pair_method,
            "lambdarank_num_pair_per_sample": args.lambdarank_num_pair_per_sample,
            "seed": args.seed,
        }
    )
    return params


def train_model(
    train_df: pd.DataFrame,
    val_df: pd.DataFrame,
    test_df: pd.DataFrame,
    label_col: str = "label_12m_excess",
    query_col: str = "query_id",
    num_boost_round: int = 500,
    early_stopping_rounds: int = 50,
    params: Dict | None = None,
    max_feature_missing_pct: float = 50.0,
    exclude_features: Iterable[str] = (),
    relevance_bins: int = 5,
    verbose_eval: int | bool = 25,
) -> Tuple[object, Dict, Dict[str, pd.DataFrame]]:
    try:
        import xgboost as xgb
    except ImportError as exc:
        raise RuntimeError("xgboost is required for training. Install it with `pip install xgboost`.") from exc

    feature_cols, feature_drop_summary = _select_feature_columns(
        train_df=train_df,
        max_missing_pct=max_feature_missing_pct,
        exclude_features=exclude_features,
    )
    params = dict(DEFAULT_PARAMS if params is None else params)
    use_early_stopping = early_stopping_rounds is not None and int(early_stopping_rounds) > 0

    dtrain = _make_dmatrix(xgb, train_df, feature_cols, label_col, query_col, relevance_bins)
    dval = _make_dmatrix(xgb, val_df, feature_cols, label_col, query_col, relevance_bins)

    evals_result = {}
    train_kwargs = dict(
        params=params,
        dtrain=dtrain,
        num_boost_round=num_boost_round,
        evals=[(dtrain, "train"), (dval, "val")],
        evals_result=evals_result,
        verbose_eval=verbose_eval,
    )
    if use_early_stopping:
        train_kwargs["early_stopping_rounds"] = int(early_stopping_rounds)
    model = xgb.train(**train_kwargs)

    rounds_trained = int(model.num_boosted_rounds())
    if use_early_stopping:
        best_iteration = int(getattr(model, "best_iteration", rounds_trained - 1))
        selected_model_score = float(getattr(model, "best_score", 0.0))
        best_model = model[: best_iteration + 1]
        selection_rule = "best_validation_iteration"
        early_stopping_metric = "val-ndcg@5"
    else:
        best_iteration = rounds_trained - 1
        val_metric_history = evals_result.get("val", {}).get("ndcg@5", [])
        selected_model_score = float(val_metric_history[-1]) if val_metric_history else 0.0
        best_model = model
        selection_rule = "fixed_round_count"
        early_stopping_metric = None

    predictions = {
        "train": _predict_frame(xgb, best_model, train_df, feature_cols),
        "val": _predict_frame(xgb, best_model, val_df, feature_cols),
        "test": _predict_frame(xgb, best_model, test_df, feature_cols),
    }

    metrics = {
        "feature_count": len(feature_cols),
        "features": feature_cols,
        "feature_drop_summary": feature_drop_summary,
        "model_params": params,
        "training_label": {
            "source_column": label_col,
            "xgboost_label_type": "query_local_integer_relevance_grade",
            "relevance_bins": relevance_bins,
        },
        "early_stopping_enabled": use_early_stopping,
        "model_selection_rule": selection_rule,
        "rounds_requested": int(num_boost_round),
        "rounds_trained_before_early_stop": rounds_trained,
        "saved_model_rounds": int(best_model.num_boosted_rounds()),
        "best_iteration": best_iteration,
        "best_score": selected_model_score,
        "early_stopping_metric": early_stopping_metric,
        "eval_history": evals_result,
        "train": evaluate_ranking_frame(
            predictions["train"],
            query_col=query_col,
            label_col=label_col,
            relevance_bins=relevance_bins,
        ),
        "val": evaluate_ranking_frame(
            predictions["val"],
            query_col=query_col,
            label_col=label_col,
            relevance_bins=relevance_bins,
        ),
        "test": evaluate_ranking_frame(
            predictions["test"],
            query_col=query_col,
            label_col=label_col,
            relevance_bins=relevance_bins,
        ),
    }
    return best_model, metrics, predictions


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Train an XGBoost LambdaMART model on prepared parquet splits.")
    parser.add_argument("--train", default=str(_DEFAULT_DATA_DIR / "lambdamart_train.parquet"), help="Training parquet path")
    parser.add_argument("--val", default=str(_DEFAULT_DATA_DIR / "lambdamart_val.parquet"), help="Validation parquet path")
    parser.add_argument("--test", default=str(_DEFAULT_DATA_DIR / "lambdamart_test.parquet"), help="Test parquet path")
    parser.add_argument("--output-dir", default=str(_DEFAULT_ARTIFACT_DIR / "model_artifacts"), help="Directory for model artifacts")
    parser.add_argument("--label-col", default="label_12m_excess", help="Label column")
    parser.add_argument("--query-col", default="query_id", help="Query/group column")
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
        help="Number of query-local relevance grades created from the continuous label for rank:ndcg",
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
        help="Automatically drop features whose train-set missingness exceeds this percentage",
    )
    parser.add_argument(
        "--exclude-features",
        default="",
        help="Comma-separated feature list to exclude manually",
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
    train_df = _load_frame(Path(args.train))
    val_df = _load_frame(Path(args.val))
    test_df = _load_frame(Path(args.test))

    model, metrics, predictions = train_model(
        train_df=train_df,
        val_df=val_df,
        test_df=test_df,
        label_col=args.label_col,
        query_col=args.query_col,
        num_boost_round=args.num_boost_round,
        early_stopping_rounds=args.early_stopping_rounds,
        params=build_xgb_params(args),
        max_feature_missing_pct=args.max_feature_missing_pct,
        exclude_features=args.exclude_features.split(","),
        relevance_bins=args.relevance_bins,
        verbose_eval=args.verbose_eval if args.verbose_eval > 0 else False,
    )

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    model_path = output_dir / "lambdamart_xgb.json"
    metrics_path = output_dir / "training_metrics.json"
    features_path = output_dir / "feature_columns.json"

    model.save_model(model_path)
    metrics_path.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    features_path.write_text(json.dumps(metrics["features"], indent=2), encoding="utf-8")

    for split_name, frame in predictions.items():
        frame.to_parquet(output_dir / f"{split_name}_predictions.parquet", index=False)

    print(
        "Training completed: "
        f"requested_rounds={metrics['rounds_requested']}, "
        f"trained_until_early_stop={metrics['rounds_trained_before_early_stop']}, "
        f"best_iteration={metrics['best_iteration']}, "
        f"saved_model_rounds={metrics['saved_model_rounds']}, "
        f"best_score={metrics['best_score']:.6f}"
    )
    if metrics["best_iteration"] == 0:
        print(
            "Warning: validation NDCG was best at the first boosting round. "
            "The model did train, but the validation set did not reward additional trees."
        )
    print(f"Saved model to {model_path}")
    print(f"Saved metrics to {metrics_path}")
    print(f"Saved predictions to {output_dir}")


if __name__ == "__main__":
    main()
