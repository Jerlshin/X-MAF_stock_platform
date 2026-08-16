"""India LambdaMART training orchestrator.

This is a thin India-specific wrapper around the existing LambdaMART walk-
forward, final-training, and comparison utilities. Its main job is to enforce
the India data decisions from the evaluation plan: run the dataset gate,
winsorize fat-tailed labels, record feature-policy choices, and save manifests.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

from investment_research.platform.paths import INDIA_MODEL_ARTIFACTS_ROOT, REPORT_ARTIFACTS_ROOT

try:
    from investment_research.data.fundamental.evaluate_india_dataset import (
        DEFAULT_BENCHMARK_STORE,
        DEFAULT_MEMBERSHIP_STORE,
        DEFAULT_PANEL,
        DEFAULT_PRICE_STORE,
        DELIVERY_FEATURES,
        LABEL_COLUMNS,
        _json_default,
        evaluate_panel,
        winsorize_labels_by_query,
    )
    from investment_research.models.fundamental.compare_lambdamart_final_models import (
        build_arg_parser as build_compare_arg_parser,
        compare_final_models,
    )
    from investment_research.models.fundamental.lambdamart_metrics import evaluate_ranking_frame
    from investment_research.models.fundamental.train_lambdamart import DEFAULT_PARAMS
    from investment_research.models.fundamental.train_lambdamart_final import (
        DEFAULT_FIXED_ROUNDS,
        build_arg_parser as build_final_arg_parser,
        run_final_training,
    )
    from investment_research.models.fundamental.train_lambdamart_walk_forward import (
        build_arg_parser as build_walk_forward_arg_parser,
        run_label_experiments,
        run_walk_forward,
    )
except ModuleNotFoundError:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from investment_research.data.fundamental.evaluate_india_dataset import (
        DEFAULT_BENCHMARK_STORE,
        DEFAULT_MEMBERSHIP_STORE,
        DEFAULT_PANEL,
        DEFAULT_PRICE_STORE,
        DELIVERY_FEATURES,
        LABEL_COLUMNS,
        _json_default,
        evaluate_panel,
        winsorize_labels_by_query,
    )
    from investment_research.models.fundamental.compare_lambdamart_final_models import (
        build_arg_parser as build_compare_arg_parser,
        compare_final_models,
    )
    from investment_research.models.fundamental.lambdamart_metrics import evaluate_ranking_frame
    from investment_research.models.fundamental.train_lambdamart import DEFAULT_PARAMS
    from investment_research.models.fundamental.train_lambdamart_final import (
        DEFAULT_FIXED_ROUNDS,
        build_arg_parser as build_final_arg_parser,
        run_final_training,
    )
    from investment_research.models.fundamental.train_lambdamart_walk_forward import (
        build_arg_parser as build_walk_forward_arg_parser,
        run_label_experiments,
        run_walk_forward,
    )


DEFAULT_OUTPUT_ROOT = str(
    INDIA_MODEL_ARTIFACTS_ROOT / "fundamental" / "lambdamart_v3_bhavcopy"
)
DEFAULT_EVAL_JSON = str(REPORT_ARTIFACTS_ROOT / "india_dataset_eval" / "eval_report.json")
DEFAULT_LABEL_EXPERIMENTS = (
    "label_12m_excess",
    "label_blended_6m12m_excess",
    "label_12m_excess_sector_demeaned",
    "label_blended_6m12m_excess_sector_demeaned",
)
STAGE_ALIASES = {
    "eval": "evaluate",
    "evaluation": "evaluate",
    "wf": "walk_forward",
    "walkforward": "walk_forward",
    "labels": "label_experiments",
    "label": "label_experiments",
    "finals": "final",
    "compare": "comparison",
}
FULL_STAGES = ("evaluate", "walk_forward", "label_experiments", "final", "comparison")


def _parse_csv(raw_value: str | Iterable[str]) -> list[str]:
    if isinstance(raw_value, str):
        return [value.strip() for value in raw_value.split(",") if value.strip()]
    return [str(value).strip() for value in raw_value if str(value).strip()]


def _safe_stem(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in value)


def _namespace_from_parser(parser: argparse.ArgumentParser, overrides: dict[str, Any]) -> argparse.Namespace:
    namespace = parser.parse_args([])
    for key, value in overrides.items():
        setattr(namespace, key, value)
    return namespace


def _normalize_stages(raw_value: str) -> list[str]:
    stages = []
    for item in _parse_csv(raw_value):
        normalized = STAGE_ALIASES.get(item.lower(), item.lower())
        if normalized == "full":
            stages.extend(FULL_STAGES)
            continue
        if normalized not in FULL_STAGES and normalized != "prepare":
            raise ValueError(f"Unknown stage: {item}")
        stages.append(normalized)
    if not stages:
        stages = list(FULL_STAGES)
    return list(dict.fromkeys(stages))


def _feature_exclusions(args: argparse.Namespace) -> list[str]:
    exclusions = _parse_csv(args.drop_features)
    if args.delivery_feature_policy == "drop":
        exclusions.extend(DELIVERY_FEATURES)
    return sorted(dict.fromkeys(feature for feature in exclusions if feature))


def prepare_training_panel(
    panel_path: Path,
    output_path: Path,
    label_cols: Iterable[str],
    winsorize_quantile: float,
    query_col: str = "query_id",
) -> dict[str, Any]:
    """Write the India training panel after label winsorization."""
    if not panel_path.exists():
        raise FileNotFoundError(f"Panel not found: {panel_path}")
    df = pd.read_parquet(panel_path).copy()
    existing_labels = [column for column in label_cols if column in df.columns]
    prepared, winsor_summary = winsorize_labels_by_query(
        df,
        existing_labels,
        quantile=winsorize_quantile,
        query_col=query_col,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    prepared.to_parquet(output_path, index=False)
    return {
        "source_panel": str(panel_path),
        "prepared_panel": str(output_path),
        "rows": int(prepared.shape[0]),
        "columns": int(prepared.shape[1]),
        "label_columns": existing_labels,
        "winsorization": winsor_summary,
    }


def _common_training_overrides(
    args: argparse.Namespace,
    data_path: Path,
    output_dir: Path,
    label_col: str,
    exclude_features: list[str],
) -> dict[str, Any]:
    return {
        "data": str(data_path),
        "output_dir": str(output_dir),
        "label_col": label_col,
        "query_col": args.query_col,
        "date_col": args.date_col,
        "min_train_queries": args.min_train_queries,
        "val_queries": args.val_queries,
        "test_queries": args.test_queries,
        "step_queries": args.step_queries,
        "purge_queries": args.purge_queries,
        "max_folds": args.max_folds,
        "num_boost_round": args.num_boost_round,
        "early_stopping_rounds": args.early_stopping_rounds,
        "relevance_bins": args.relevance_bins,
        "verbose_eval": args.verbose_eval,
        "max_feature_missing_pct": args.max_feature_missing_pct,
        "exclude_features": ",".join(exclude_features),
        "cross_sectional_preprocess": args.cross_sectional_preprocess,
        "preprocess_clip": args.preprocess_clip,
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


def _run_evaluation_stage(args: argparse.Namespace, output_root: Path) -> dict[str, Any]:
    eval_parser = argparse.ArgumentParser(add_help=False)
    from investment_research.data.fundamental.evaluate_india_dataset import build_arg_parser as build_eval_arg_parser

    eval_parser = build_eval_arg_parser()
    eval_args = eval_parser.parse_args([])
    eval_args.panel = args.panel
    eval_args.price_store = args.price_store
    eval_args.benchmark_store = args.benchmark_store
    eval_args.membership_store = args.membership_store
    eval_args.benchmark_name = args.benchmark_name
    eval_args.output_json = args.eval_json
    eval_args.output_dir = str(Path(args.eval_json).parent)
    eval_args.fail_on_blocking = args.fail_on_eval_blocking
    eval_args.skip_store_checks = args.skip_store_checks
    eval_args.label_col = args.primary_label
    eval_args.query_col = args.query_col
    eval_args.date_col = args.date_col
    eval_args.winsorize_quantile = args.winsorize_labels
    eval_args.max_feature_missing_pct = args.max_feature_missing_pct
    eval_args.min_train_queries = args.min_train_queries
    eval_args.val_queries = args.val_queries
    eval_args.test_queries = args.test_queries
    eval_args.step_queries = args.step_queries
    eval_args.purge_queries = args.purge_queries if args.purge_queries is not None else 3

    report, exit_code = evaluate_panel(eval_args)
    output_path = Path(args.eval_json)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, default=_json_default) + "\n", encoding="utf-8")
    if exit_code != 0:
        raise RuntimeError(
            f"India dataset evaluation has blocking failures. See {output_path} "
            "or rerun with --no-fail-on-eval-blocking to continue intentionally."
        )
    return {
        "report_path": str(output_path),
        "summary": report.get("summary", {}),
        "output_root": str(output_root),
    }


def _write_oos_breakdowns(
    predictions_path: Path,
    output_dir: Path,
    label_col: str,
    query_col: str,
    date_col: str,
) -> dict[str, Any]:
    if not predictions_path.exists():
        return {"available": False, "reason": f"predictions file not found: {predictions_path}"}
    predictions = pd.read_parquet(predictions_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    outputs: dict[str, Any] = {"available": True}

    if date_col in predictions.columns:
        rows = []
        predictions[date_col] = pd.to_datetime(predictions[date_col], errors="coerce")
        for year, group in predictions.groupby(predictions[date_col].dt.year, dropna=True):
            metrics = evaluate_ranking_frame(group, query_col=query_col, label_col=label_col)
            row = {"year": int(year)}
            row.update(metrics)
            rows.append(row)
        if rows:
            by_year = pd.DataFrame(rows).sort_values("year")
            path = output_dir / "oos_metrics_by_year.csv"
            by_year.to_csv(path, index=False)
            outputs["by_year"] = str(path)

    regime_col = next(
        (column for column in ("regime", "market_regime", "risk_regime", "regime_label") if column in predictions.columns),
        "",
    )
    if regime_col:
        rows = []
        for regime, group in predictions.groupby(regime_col, dropna=False):
            metrics = evaluate_ranking_frame(group, query_col=query_col, label_col=label_col)
            row = {"regime": str(regime)}
            row.update(metrics)
            rows.append(row)
        if rows:
            by_regime = pd.DataFrame(rows).sort_values("regime")
            path = output_dir / "oos_metrics_by_regime.csv"
            by_regime.to_csv(path, index=False)
            outputs["by_regime"] = str(path)
            outputs["regime_col"] = regime_col
    else:
        outputs["by_regime"] = "not_available_no_regime_column"
    return outputs


def _select_final_rounds(output_root: Path, requested_rounds: int) -> tuple[int, dict[str, Any]]:
    if requested_rounds > 0:
        return int(requested_rounds), {"selection": "explicit", "rounds": int(requested_rounds)}
    fold_metrics_path = output_root / "walk_forward_artifacts" / "fold_metrics.csv"
    if fold_metrics_path.exists():
        folds = pd.read_csv(fold_metrics_path)
        for column in ("saved_model_rounds", "best_iteration"):
            if column in folds.columns and folds[column].notna().any():
                values = pd.to_numeric(folds[column], errors="coerce").dropna()
                if column == "best_iteration":
                    values = values + 1
                rounds = max(1, int(round(float(values.median()))))
                return rounds, {
                    "selection": f"median_{column}_from_walk_forward",
                    "rounds": rounds,
                    "source": str(fold_metrics_path),
                    "values": [int(value) for value in values.tolist()],
                }
    return DEFAULT_FIXED_ROUNDS, {
        "selection": "default_fixed_rounds_no_walk_forward_metrics",
        "rounds": DEFAULT_FIXED_ROUNDS,
    }


def _augment_final_manifest(artifact_dir: Path, data_preparation: dict[str, Any]) -> None:
    manifest_path = artifact_dir / "final_model_manifest.json"
    if not manifest_path.exists():
        return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["india_data_preparation"] = data_preparation
    manifest_path.write_text(json.dumps(manifest, indent=2, default=_json_default) + "\n", encoding="utf-8")


def run_india_training(args: argparse.Namespace) -> dict[str, Any]:
    output_root = Path(args.output_root)
    panel_path = Path(args.panel)
    stages = _normalize_stages(args.stages)
    if args.skip_evaluation and "evaluate" in stages:
        stages.remove("evaluate")
    exclude_features = _feature_exclusions(args)
    label_cols = list(
        dict.fromkeys(
            [
                args.primary_label,
                args.challenger_label,
                *_parse_csv(args.label_experiments),
                *LABEL_COLUMNS,
            ]
        )
    )
    prepared_path = output_root / "training_inputs" / "lambdamart_raw_IN_prepared.parquet"

    summary: dict[str, Any] = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "stages": stages,
        "panel": str(panel_path),
        "output_root": str(output_root),
        "primary_label": args.primary_label,
        "challenger_label": args.challenger_label,
        "feature_policy": {
            "delivery_feature_policy": args.delivery_feature_policy,
            "exclude_features": exclude_features,
            "max_feature_missing_pct": args.max_feature_missing_pct,
        },
        "data_preparation": {
            "prepared_panel": str(prepared_path),
            "winsorize_labels": args.winsorize_labels,
            "label_columns": label_cols,
        },
        "outputs": {},
    }

    if args.dry_run:
        summary["dry_run"] = True
        return summary

    if "evaluate" in stages:
        print("Running India dataset evaluation gate...")
        summary["outputs"]["evaluation"] = _run_evaluation_stage(args, output_root)

    if any(stage in stages for stage in ("prepare", "walk_forward", "label_experiments", "final", "comparison")):
        print("Preparing India training panel...")
        prep_summary = prepare_training_panel(
            panel_path,
            prepared_path,
            label_cols=label_cols,
            winsorize_quantile=args.winsorize_labels,
            query_col=args.query_col,
        )
        prep_summary["feature_exclusions"] = exclude_features
        prep_summary["delivery_feature_policy"] = args.delivery_feature_policy
        summary["data_preparation"] = prep_summary

    if "walk_forward" in stages:
        print(f"Running walk-forward validation for {args.primary_label}...")
        wf_args = _namespace_from_parser(
            build_walk_forward_arg_parser(),
            _common_training_overrides(
                args,
                prepared_path,
                output_root / "walk_forward_artifacts",
                args.primary_label,
                exclude_features,
            ),
        )
        wf_args.label_cols = ""
        wf_args.run_label_experiments = False
        wf_summary = run_walk_forward(wf_args)
        breakdowns = _write_oos_breakdowns(
            output_root / "walk_forward_artifacts" / "all_test_predictions.parquet",
            output_root / "walk_forward_artifacts",
            label_col=args.primary_label,
            query_col=args.query_col,
            date_col=args.date_col,
        )
        wf_summary["breakdowns"] = breakdowns
        summary["outputs"]["walk_forward"] = wf_summary

    if "label_experiments" in stages:
        print("Running India label experiments...")
        labels = _parse_csv(args.label_experiments)
        exp_args = _namespace_from_parser(
            build_walk_forward_arg_parser(),
            _common_training_overrides(
                args,
                prepared_path,
                output_root / "label_experiments",
                args.primary_label,
                exclude_features,
            ),
        )
        exp_args.label_cols = ",".join(labels)
        exp_args.run_label_experiments = False
        summary["outputs"]["label_experiments"] = run_label_experiments(exp_args)

    if "final" in stages:
        rounds, round_summary = _select_final_rounds(output_root, args.final_num_boost_round)
        summary["outputs"]["final_round_selection"] = round_summary
        print(f"Training final primary model ({args.primary_label}) for {rounds} rounds...")
        primary_dir = output_root / "final_model_artifacts_12m"
        final_primary = _namespace_from_parser(
            build_final_arg_parser(),
            {
                **_common_training_overrides(args, prepared_path, primary_dir, args.primary_label, exclude_features),
                "walk_forward_summary": str(output_root / "walk_forward_artifacts" / "walk_forward_summary.json"),
                "model_version": args.primary_model_version,
                "num_boost_round": rounds,
                "save_predictions": args.save_final_predictions,
                "market": "INDIA",
                "ownership_promotion_evidence": getattr(
                    args, "ownership_promotion_evidence", ""
                ),
            },
        )
        primary_manifest = run_final_training(final_primary)
        _augment_final_manifest(primary_dir, summary["data_preparation"])

        print(f"Training final challenger model ({args.challenger_label}) for {rounds} rounds...")
        challenger_dir = output_root / "final_model_artifacts_blended"
        challenger_summary = output_root / "label_experiments" / _safe_stem(args.challenger_label) / "walk_forward_summary.json"
        final_challenger = _namespace_from_parser(
            build_final_arg_parser(),
            {
                **_common_training_overrides(args, prepared_path, challenger_dir, args.challenger_label, exclude_features),
                "walk_forward_summary": str(challenger_summary),
                "model_version": args.challenger_model_version,
                "num_boost_round": rounds,
                "save_predictions": args.save_final_predictions,
                "market": "INDIA",
                "ownership_promotion_evidence": getattr(
                    args, "ownership_promotion_evidence", ""
                ),
            },
        )
        challenger_manifest = run_final_training(final_challenger)
        _augment_final_manifest(challenger_dir, summary["data_preparation"])
        summary["outputs"]["final_models"] = {
            "primary": primary_manifest,
            "challenger": challenger_manifest,
        }

    if "comparison" in stages:
        print("Comparing India final primary/challenger/ensemble models...")
        test_data = Path(args.test_data) if args.test_data else output_root / "lambdamart_test.parquet"
        if not test_data.exists():
            test_data = prepared_path
        compare_args = _namespace_from_parser(
            build_compare_arg_parser(),
            {
                "primary_artifact_dir": str(output_root / "final_model_artifacts_12m"),
                "challenger_artifact_dir": str(output_root / "final_model_artifacts_blended"),
                "primary_name": args.primary_name,
                "challenger_name": args.challenger_name,
                "test_data": str(test_data),
                "output_dir": str(output_root / "final_model_comparison"),
                "k_values": args.k_values,
                "id_col": "ticker",
                "evaluation_label_cols": args.evaluation_label_cols,
                "cross_sectional_preprocess": args.compare_preprocess_override,
            },
        )
        summary["outputs"]["comparison"] = compare_final_models(compare_args)

    output_root.mkdir(parents=True, exist_ok=True)
    summary_path = output_root / "india_training_summary.json"
    summary["summary_path"] = str(summary_path)
    summary_path.write_text(json.dumps(summary, indent=2, default=_json_default) + "\n", encoding="utf-8")
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Evaluate and train the India LambdaMART model pipeline.")
    parser.add_argument("--panel", default=DEFAULT_PANEL)
    parser.add_argument("--output-root", default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--stages", default=",".join(FULL_STAGES), help="Comma-separated stages, or full")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-evaluation", action="store_true")
    parser.add_argument("--eval-json", default=DEFAULT_EVAL_JSON)
    parser.add_argument("--fail-on-eval-blocking", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--price-store", default=DEFAULT_PRICE_STORE)
    parser.add_argument("--benchmark-store", default=DEFAULT_BENCHMARK_STORE)
    parser.add_argument("--membership-store", default=DEFAULT_MEMBERSHIP_STORE)
    parser.add_argument("--benchmark-name", default="auto")
    parser.add_argument("--skip-store-checks", action="store_true")
    parser.add_argument("--primary-label", default="label_12m_excess")
    parser.add_argument("--challenger-label", default="label_blended_6m12m_excess")
    parser.add_argument("--label-experiments", default=",".join(DEFAULT_LABEL_EXPERIMENTS))
    parser.add_argument("--evaluation-label-cols", default="label_12m_excess,label_blended_6m12m_excess")
    parser.add_argument("--query-col", default="query_id")
    parser.add_argument("--date-col", default="rebalance_date")
    parser.add_argument("--winsorize-labels", type=float, default=0.01)
    parser.add_argument(
        "--delivery-feature-policy",
        choices=("keep", "drop"),
        default="keep",
        help="Keep delivery features with NaN by default, or exclude them from training.",
    )
    parser.add_argument("--drop-features", default="", help="Comma-separated manual feature exclusions")
    parser.add_argument("--test-data", default="", help="Optional comparison/test panel path")
    parser.add_argument("--primary-model-version", default="india_lambdamart_v1_12m")
    parser.add_argument("--challenger-model-version", default="india_lambdamart_v1_blended")
    parser.add_argument("--primary-name", default="india_12m")
    parser.add_argument("--challenger-name", default="india_blended")
    parser.add_argument("--k-values", default="5,10")
    parser.add_argument("--compare-preprocess-override", default="")
    parser.add_argument("--save-final-predictions", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument(
        "--ownership-promotion-evidence",
        default="",
        help="Passed Phase 6 evidence JSON; mandatory if final features include ownership",
    )

    parser.add_argument("--min-train-queries", type=int, default=16)
    parser.add_argument("--val-queries", type=int, default=4)
    parser.add_argument("--test-queries", type=int, default=4)
    parser.add_argument("--step-queries", type=int, default=4)
    parser.add_argument("--purge-queries", type=int, default=3)
    parser.add_argument("--max-folds", type=int, default=None)
    parser.add_argument("--num-boost-round", type=int, default=500)
    parser.add_argument("--early-stopping-rounds", type=int, default=50)
    parser.add_argument(
        "--final-num-boost-round",
        type=int,
        default=0,
        help="Fixed final rounds. Use 0 to select median walk-forward rounds, falling back to the US default.",
    )
    parser.add_argument("--relevance-bins", type=int, default=5)
    parser.add_argument("--verbose-eval", type=int, default=25)
    parser.add_argument("--max-feature-missing-pct", type=float, default=50.0)
    parser.add_argument(
        "--cross-sectional-preprocess",
        choices=("none", "zscore", "robust_zscore", "rank"),
        default="robust_zscore",
    )
    parser.add_argument("--preprocess-clip", type=float, default=5.0)
    parser.add_argument("--eta", type=float, default=DEFAULT_PARAMS["eta"])
    parser.add_argument("--max-depth", type=int, default=DEFAULT_PARAMS["max_depth"])
    parser.add_argument("--min-child-weight", type=float, default=DEFAULT_PARAMS["min_child_weight"])
    parser.add_argument("--gamma", type=float, default=DEFAULT_PARAMS["gamma"])
    parser.add_argument("--subsample", type=float, default=DEFAULT_PARAMS["subsample"])
    parser.add_argument("--colsample-bytree", type=float, default=DEFAULT_PARAMS["colsample_bytree"])
    parser.add_argument("--reg-alpha", type=float, default=DEFAULT_PARAMS["reg_alpha"])
    parser.add_argument("--reg-lambda", type=float, default=DEFAULT_PARAMS["reg_lambda"])
    parser.add_argument(
        "--lambdarank-pair-method",
        choices=("mean", "topk"),
        default=DEFAULT_PARAMS["lambdarank_pair_method"],
    )
    parser.add_argument(
        "--lambdarank-num-pair-per-sample",
        type=int,
        default=DEFAULT_PARAMS["lambdarank_num_pair_per_sample"],
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_PARAMS["seed"])
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    if args.preprocess_clip <= 0:
        args.preprocess_clip = None
    summary = run_india_training(args)
    print("India LambdaMART pipeline complete.")
    print(f"  stages: {', '.join(summary['stages'])}")
    print(f"  output_root: {summary['output_root']}")
    if summary.get("summary_path"):
        print(f"  summary: {summary['summary_path']}")
    if summary.get("dry_run"):
        print("  dry_run: no files were written and no training was started")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
