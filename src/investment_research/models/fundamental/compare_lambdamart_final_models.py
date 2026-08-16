"""Compare two saved final LambdaMART model bundles on the same test panel."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Sequence

import pandas as pd

from investment_research.platform.paths import US_DATASETS_ROOT, US_MODEL_ARTIFACTS_ROOT

try:
    from investment_research.models.fundamental.lambdamart_metrics import evaluate_ranking_frame
    from investment_research.models.fundamental.test_lambdamart_final_model import (
        _load_json,
        _load_test_frame,
        _score_frame,
        _validate_features,
    )
    from investment_research.models.fundamental.train_lambdamart_walk_forward import (
        _json_default,
        apply_cross_sectional_preprocessing,
    )
except ModuleNotFoundError:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from investment_research.models.fundamental.lambdamart_metrics import evaluate_ranking_frame
    from investment_research.models.fundamental.test_lambdamart_final_model import (
        _load_json,
        _load_test_frame,
        _score_frame,
        _validate_features,
    )
    from investment_research.models.fundamental.train_lambdamart_walk_forward import (
        _json_default,
        apply_cross_sectional_preprocessing,
    )


_US_LAMBDAMART_DATA = US_DATASETS_ROOT / "lambdamart" / "v2_sector_regime"
_US_LAMBDAMART_ARTIFACTS = (
    US_MODEL_ARTIFACTS_ROOT / "fundamental" / "lambdamart_v2_sector_regime"
)
DEFAULT_PRIMARY_ARTIFACT_DIR = _US_LAMBDAMART_ARTIFACTS / "final_model_artifacts_12m"
DEFAULT_CHALLENGER_ARTIFACT_DIR = _US_LAMBDAMART_ARTIFACTS / "final_model_artifacts_blended"
DEFAULT_TEST_DATA = _US_LAMBDAMART_DATA / "lambdamart_test.parquet"
DEFAULT_OUTPUT_DIR = _US_LAMBDAMART_ARTIFACTS / "final_model_comparison"
DEFAULT_EVALUATION_LABEL_COLS = "label_12m_excess,label_blended_6m12m_excess"
ENSEMBLE_METHOD_WEIGHTS = {
    "weighted_rank_50_50": (0.5, 0.5),
    "weighted_rank_60_40": (0.6, 0.4),
    "weighted_rank_70_30": (0.7, 0.3),
}


def _parse_csv(raw_value: str) -> List[str]:
    return [value.strip() for value in raw_value.split(",") if value.strip()]


def _load_model_spec(artifact_dir: Path, name: str) -> Dict:
    manifest = _load_json(artifact_dir / "final_model_manifest.json")
    feature_cols = _load_json(artifact_dir / "feature_columns.json")
    return {
        "name": name,
        "artifact_dir": artifact_dir,
        "manifest": manifest,
        "feature_cols": feature_cols,
        "model_path": Path(manifest["canonical_model_path"]),
        "label_col": manifest.get("label_col", "label_12m_excess"),
        "query_col": manifest.get("query_col", "query_id"),
        "date_col": manifest.get("date_col", "rebalance_date"),
        "preprocessing": manifest.get("preprocessing", {}),
    }


def _prepare_frame_for_model(df: pd.DataFrame, spec: Dict, preprocess_override: str = "") -> pd.DataFrame:
    feature_cols = spec["feature_cols"]
    _validate_features(df, feature_cols)

    preprocessing = spec.get("preprocessing", {})
    mode = preprocess_override or preprocessing.get("mode", "none")
    clip_value = preprocessing.get("clip_value")
    prepared = df.copy()
    if mode != "none":
        prepared = apply_cross_sectional_preprocessing(
            prepared,
            feature_cols,
            query_col=spec["query_col"],
            mode=mode,
            clip_value=clip_value,
        )
    return prepared


def score_model_on_frame(df: pd.DataFrame, spec: Dict, preprocess_override: str = "") -> pd.DataFrame:
    prepared = _prepare_frame_for_model(df, spec, preprocess_override=preprocess_override)
    scored = _score_frame(spec["model_path"], prepared, spec["feature_cols"])
    return scored.rename(columns={"prediction": f"prediction_{spec['name']}"})


def _top_members(frame: pd.DataFrame, prediction_col: str, k: int) -> pd.DataFrame:
    return frame.sort_values(prediction_col, ascending=False).head(k).copy()


def rank_normalize_by_query(
    frame: pd.DataFrame,
    prediction_col: str,
    query_col: str = "query_id",
) -> pd.Series:
    """Normalize prediction ranks to [0, 1] within each query, where higher is better."""
    group = frame.groupby(query_col, sort=False)[prediction_col]
    ranks = group.rank(method="average", ascending=True)
    sizes = group.transform("size")
    denominator = sizes - 1
    normalized = (ranks - 1.0) / denominator.where(denominator != 0, 1)
    return normalized.where(denominator != 0, 1.0).astype(float)


def zscore_by_query(
    frame: pd.DataFrame,
    prediction_col: str,
    query_col: str = "query_id",
) -> pd.Series:
    """Z-normalize predictions within each query, returning 0 for constant groups."""

    def _transform(series: pd.Series) -> pd.Series:
        values = series.astype(float)
        std = values.std(ddof=0)
        if pd.isna(std) or std == 0:
            return values.where(values.isna(), 0.0)
        return (values - values.mean()) / std

    return frame.groupby(query_col, sort=False)[prediction_col].transform(_transform).astype(float)


def build_ensemble_predictions(
    frame: pd.DataFrame,
    primary_prediction_col: str,
    challenger_prediction_col: str,
    query_col: str = "query_id",
) -> tuple[pd.DataFrame, Dict[str, str]]:
    """Attach candidate ensemble score columns and return method-to-column mapping."""
    scored = frame.copy()
    scored["rank_norm_primary"] = rank_normalize_by_query(scored, primary_prediction_col, query_col=query_col)
    scored["rank_norm_challenger"] = rank_normalize_by_query(scored, challenger_prediction_col, query_col=query_col)
    scored["zscore_primary"] = zscore_by_query(scored, primary_prediction_col, query_col=query_col)
    scored["zscore_challenger"] = zscore_by_query(scored, challenger_prediction_col, query_col=query_col)

    method_columns: Dict[str, str] = {}
    for method, (primary_weight, challenger_weight) in ENSEMBLE_METHOD_WEIGHTS.items():
        column = f"ensemble_{method}"
        scored[column] = (
            primary_weight * scored["rank_norm_primary"]
            + challenger_weight * scored["rank_norm_challenger"]
        )
        method_columns[method] = column

    borda_column = "ensemble_borda_equal"
    scored[borda_column] = scored["rank_norm_primary"] + scored["rank_norm_challenger"]
    method_columns["borda_equal"] = borda_column

    zscore_column = "ensemble_zscore_average_equal"
    scored[zscore_column] = (scored["zscore_primary"] + scored["zscore_challenger"]) / 2.0
    method_columns["zscore_average_equal"] = zscore_column
    return scored, method_columns


def sector_exposure(frame: pd.DataFrame, prediction_col: str, k_values: Sequence[int]) -> pd.DataFrame:
    rows = []
    if "sector" not in frame.columns:
        return pd.DataFrame(columns=["k", "sector", "count", "weight"])

    for k in k_values:
        top = _top_members(frame, prediction_col, k)
        counts = top["sector"].fillna("Unknown").value_counts().sort_index()
        for sector, count in counts.items():
            rows.append(
                {
                    "k": int(k),
                    "sector": sector,
                    "count": int(count),
                    "weight": float(count / max(len(top), 1)),
                }
            )
    return pd.DataFrame(rows)


def ensemble_sector_exposure(
    frame: pd.DataFrame,
    method_columns: Dict[str, str],
    k_values: Sequence[int],
) -> pd.DataFrame:
    rows = []
    for method, prediction_col in method_columns.items():
        exposure = sector_exposure(frame, prediction_col, k_values)
        if exposure.empty:
            continue
        exposure.insert(0, "method", method)
        rows.append(exposure)
    if not rows:
        return pd.DataFrame(columns=["method", "k", "sector", "count", "weight"])
    return pd.concat(rows, ignore_index=True)


def prediction_overlap(
    frame: pd.DataFrame,
    primary_prediction_col: str,
    challenger_prediction_col: str,
    k_values: Sequence[int],
    id_col: str = "ticker",
) -> Dict[str, Dict]:
    if id_col not in frame.columns:
        raise ValueError(f"Cannot compute prediction overlap without id column: {id_col}")

    overlap = {}
    for k in k_values:
        primary_ids = _top_members(frame, primary_prediction_col, k)[id_col].astype(str).tolist()
        challenger_ids = _top_members(frame, challenger_prediction_col, k)[id_col].astype(str).tolist()
        primary_set = set(primary_ids)
        challenger_set = set(challenger_ids)
        intersection = sorted(primary_set & challenger_set)
        union = primary_set | challenger_set
        overlap[f"top_{k}"] = {
            "k": int(k),
            "primary_count": len(primary_set),
            "challenger_count": len(challenger_set),
            "overlap_count": len(intersection),
            "overlap_rate_vs_k": float(len(intersection) / k) if k else 0.0,
            "jaccard": float(len(intersection) / len(union)) if union else 0.0,
            "overlap_ids": intersection,
            "primary_only_ids": sorted(primary_set - challenger_set),
            "challenger_only_ids": sorted(challenger_set - primary_set),
        }
    return overlap


def _query_overlap_summary(
    scored: pd.DataFrame,
    query_col: str,
    primary_prediction_col: str,
    challenger_prediction_col: str,
    k_values: Sequence[int],
    id_col: str,
) -> pd.DataFrame:
    rows = []
    for query_value, group in scored.groupby(query_col, sort=True):
        overlap = prediction_overlap(
            group,
            primary_prediction_col,
            challenger_prediction_col,
            k_values,
            id_col=id_col,
        )
        for key, values in overlap.items():
            rows.append(
                {
                    "query_id": query_value,
                    "k": values["k"],
                    "overlap_count": values["overlap_count"],
                    "overlap_rate_vs_k": values["overlap_rate_vs_k"],
                    "jaccard": values["jaccard"],
                }
            )
    return pd.DataFrame(rows)


def _ensemble_query_overlap_summary(
    scored: pd.DataFrame,
    query_col: str,
    source_prediction_cols: Dict[str, str],
    method_columns: Dict[str, str],
    k_values: Sequence[int],
    id_col: str,
) -> pd.DataFrame:
    rows = []
    for query_value, group in scored.groupby(query_col, sort=True):
        for method, ensemble_col in method_columns.items():
            ensemble_ids_by_k = {
                k: set(_top_members(group, ensemble_col, k)[id_col].astype(str).tolist())
                for k in k_values
            }
            for source_name, source_col in source_prediction_cols.items():
                for k in k_values:
                    source_ids = set(_top_members(group, source_col, k)[id_col].astype(str).tolist())
                    ensemble_ids = ensemble_ids_by_k[k]
                    union = ensemble_ids | source_ids
                    intersection = sorted(ensemble_ids & source_ids)
                    rows.append(
                        {
                            "query_id": query_value,
                            "method": method,
                            "source_model": source_name,
                            "k": int(k),
                            "overlap_count": int(len(intersection)),
                            "overlap_rate_vs_k": float(len(intersection) / k) if k else 0.0,
                            "jaccard": float(len(intersection) / len(union)) if union else 0.0,
                            "overlap_ids": ",".join(intersection),
                        }
                    )
    return pd.DataFrame(rows)


def _top_table(
    latest: pd.DataFrame,
    model_name: str,
    prediction_col: str,
    all_prediction_cols: Sequence[str],
    k_values: Sequence[int],
    label_cols: Iterable[str],
) -> pd.DataFrame:
    rows = []
    keep_cols = ["ticker", "sector", *all_prediction_cols, *label_cols]
    keep_cols = [column for column in keep_cols if column in latest.columns]
    for k in k_values:
        top = _top_members(latest, prediction_col, k)
        for rank, (_, row) in enumerate(top[keep_cols].iterrows(), start=1):
            item = {"model": model_name, "k": int(k), "rank": int(rank)}
            item.update(row.to_dict())
            rows.append(item)
    return pd.DataFrame(rows)


def _ensemble_top_table(
    latest: pd.DataFrame,
    method_columns: Dict[str, str],
    k_values: Sequence[int],
    label_cols: Iterable[str],
) -> pd.DataFrame:
    rows = []
    all_prediction_cols = list(method_columns.values())
    keep_cols = ["ticker", "sector", *all_prediction_cols, *label_cols]
    keep_cols = [column for column in keep_cols if column in latest.columns]
    for method, prediction_col in method_columns.items():
        for k in k_values:
            top = _top_members(latest, prediction_col, k)
            for rank, (_, row) in enumerate(top[keep_cols].iterrows(), start=1):
                item = {"method": method, "k": int(k), "rank": int(rank)}
                item.update(row.to_dict())
                rows.append(item)
    return pd.DataFrame(rows)


def _metrics_for_labels(scored: pd.DataFrame, query_col: str, label_cols: Iterable[str], prediction_col: str) -> Dict:
    metrics = {}
    for label_col in label_cols:
        if label_col not in scored.columns or scored[label_col].isna().all():
            continue
        temp = scored.rename(columns={prediction_col: "prediction"})
        metrics[label_col] = evaluate_ranking_frame(temp, query_col=query_col, label_col=label_col)
    return metrics


def _combined_metric_score(metrics: Dict, label_col: str = "label_12m_excess") -> float:
    label_metrics = metrics.get(label_col, {})
    return float(
        label_metrics.get("rank_ic", 0.0)
        + label_metrics.get("long_short_spread@5", 0.0)
        + label_metrics.get("ndcg@5", 0.0)
    )


def select_ensemble_method(
    source_metrics: Dict[str, Dict],
    ensemble_metrics: Dict[str, Dict],
    preferred_method: str = "weighted_rank_60_40",
    label_col: str = "label_12m_excess",
) -> Dict:
    """Select the default ensemble method using deterministic guardrails."""
    preferred = ensemble_metrics.get(preferred_method, {}).get(label_col, {})
    source_label_metrics = [
        metrics.get(label_col, {})
        for metrics in source_metrics.values()
        if label_col in metrics
    ]
    if preferred and source_label_metrics:
        preferred_rank_ic = float(preferred.get("rank_ic", 0.0))
        preferred_spread = float(preferred.get("long_short_spread@5", 0.0))
        rank_ic_floor = min(float(metrics.get("rank_ic", 0.0)) for metrics in source_label_metrics)
        spread_floor = min(float(metrics.get("long_short_spread@5", 0.0)) for metrics in source_label_metrics)
        if preferred_rank_ic >= rank_ic_floor and preferred_spread >= spread_floor:
            return {
                "method": preferred_method,
                "selection_reason": (
                    f"{preferred_method} met guardrails: rank_ic >= {rank_ic_floor:.6f} "
                    f"and long_short_spread@5 >= {spread_floor:.6f} on {label_col}."
                ),
                "selection_score": _combined_metric_score(ensemble_metrics[preferred_method], label_col=label_col),
            }

    selected_method = max(
        ensemble_metrics,
        key=lambda method: _combined_metric_score(ensemble_metrics[method], label_col=label_col),
    )
    return {
        "method": selected_method,
        "selection_reason": (
            f"{preferred_method} failed guardrails; selected highest "
            f"rank_ic + long_short_spread@5 + ndcg@5 on {label_col}."
        ),
        "selection_score": _combined_metric_score(ensemble_metrics[selected_method], label_col=label_col),
    }


def validate_ensemble_methods(
    scored: pd.DataFrame,
    query_col: str,
    date_col: str,
    primary_prediction_col: str,
    challenger_prediction_col: str,
    primary_name: str,
    challenger_name: str,
    label_cols: Sequence[str],
    k_values: Sequence[int],
    id_col: str,
) -> Dict:
    """Compute ensemble candidates, metrics, latest holdings, exposure, and overlap."""
    ensemble_scored, method_columns = build_ensemble_predictions(
        scored,
        primary_prediction_col,
        challenger_prediction_col,
        query_col=query_col,
    )
    latest_date = ensemble_scored[date_col].max() if date_col in ensemble_scored.columns else None
    latest = (
        ensemble_scored[ensemble_scored[date_col].eq(latest_date)].copy()
        if latest_date is not None
        else ensemble_scored.copy()
    )
    source_metrics = {
        primary_name: _metrics_for_labels(ensemble_scored, query_col, label_cols, primary_prediction_col),
        challenger_name: _metrics_for_labels(ensemble_scored, query_col, label_cols, challenger_prediction_col),
    }
    ensemble_metrics = {
        method: _metrics_for_labels(ensemble_scored, query_col, label_cols, prediction_col)
        for method, prediction_col in method_columns.items()
    }
    selected = select_ensemble_method(source_metrics, ensemble_metrics)
    top_holdings = _ensemble_top_table(latest, method_columns, k_values, label_cols)
    sector_summary = ensemble_sector_exposure(latest, method_columns, k_values)
    query_overlap = _ensemble_query_overlap_summary(
        ensemble_scored,
        query_col,
        {primary_name: primary_prediction_col, challenger_name: challenger_prediction_col},
        method_columns,
        k_values,
        id_col=id_col,
    )
    return {
        "scored": ensemble_scored,
        "method_columns": method_columns,
        "source_metrics": source_metrics,
        "ensemble_metrics": ensemble_metrics,
        "selected": selected,
        "latest_date": latest_date,
        "top_holdings": top_holdings,
        "sector_summary": sector_summary,
        "query_overlap": query_overlap,
    }


def compare_final_models(args: argparse.Namespace) -> Dict:
    primary = _load_model_spec(Path(args.primary_artifact_dir), args.primary_name)
    challenger = _load_model_spec(Path(args.challenger_artifact_dir), args.challenger_name)
    if primary["query_col"] != challenger["query_col"]:
        raise ValueError(f"Model query columns differ: {primary['query_col']} vs {challenger['query_col']}")
    if primary["date_col"] != challenger["date_col"]:
        raise ValueError(f"Model date columns differ: {primary['date_col']} vs {challenger['date_col']}")

    query_col = primary["query_col"]
    date_col = primary["date_col"]
    k_values = [int(value) for value in _parse_csv(args.k_values)]
    label_cols = _parse_csv(args.evaluation_label_cols)

    df = _load_test_frame(Path(args.test_data), query_col=query_col, date_col=date_col)
    primary_scored = score_model_on_frame(df, primary, preprocess_override=args.cross_sectional_preprocess)
    challenger_scored = score_model_on_frame(df, challenger, preprocess_override=args.cross_sectional_preprocess)

    id_cols = [column for column in [query_col, date_col, args.id_col, "sector", *label_cols] if column in df.columns]
    scored = primary_scored[id_cols + [f"prediction_{primary['name']}"]].merge(
        challenger_scored[[query_col, args.id_col, f"prediction_{challenger['name']}"]],
        on=[query_col, args.id_col],
        how="inner",
        validate="one_to_one",
    )

    latest_date = scored[date_col].max() if date_col in scored.columns else None
    latest = scored[scored[date_col].eq(latest_date)].copy() if latest_date is not None else scored.copy()

    primary_pred = f"prediction_{primary['name']}"
    challenger_pred = f"prediction_{challenger['name']}"
    primary_sector = sector_exposure(latest, primary_pred, k_values)
    challenger_sector = sector_exposure(latest, challenger_pred, k_values)
    primary_sector.insert(0, "model", primary["name"])
    challenger_sector.insert(0, "model", challenger["name"])
    sector_summary = pd.concat([primary_sector, challenger_sector], ignore_index=True)

    latest_overlap = prediction_overlap(
        latest,
        primary_pred,
        challenger_pred,
        k_values,
        id_col=args.id_col,
    )
    query_overlap = _query_overlap_summary(
        scored,
        query_col,
        primary_pred,
        challenger_pred,
        k_values,
        id_col=args.id_col,
    )
    overlap_by_k = (
        query_overlap.groupby("k")[["overlap_count", "overlap_rate_vs_k", "jaccard"]]
        .mean()
        .reset_index()
        .to_dict(orient="records")
        if not query_overlap.empty
        else []
    )

    top_holdings = pd.concat(
        [
            _top_table(latest, primary["name"], primary_pred, [primary_pred, challenger_pred], k_values, label_cols),
            _top_table(
                latest,
                challenger["name"],
                challenger_pred,
                [primary_pred, challenger_pred],
                k_values,
                label_cols,
            ),
        ],
        ignore_index=True,
    )
    ensemble_validation = validate_ensemble_methods(
        scored=scored,
        query_col=query_col,
        date_col=date_col,
        primary_prediction_col=primary_pred,
        challenger_prediction_col=challenger_pred,
        primary_name=primary["name"],
        challenger_name=challenger["name"],
        label_cols=label_cols,
        k_values=k_values,
        id_col=args.id_col,
    )

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    scored.to_parquet(output_dir / "model_comparison_predictions.parquet", index=False)
    sector_summary.to_csv(output_dir / "latest_sector_exposure.csv", index=False)
    top_holdings.to_csv(output_dir / "latest_top_holdings.csv", index=False)
    query_overlap.to_csv(output_dir / "query_overlap.csv", index=False)
    ensemble_predictions_path = output_dir / "ensemble_predictions.parquet"
    ensemble_top_holdings_path = output_dir / "ensemble_latest_top_holdings.csv"
    ensemble_sector_exposure_path = output_dir / "ensemble_latest_sector_exposure.csv"
    ensemble_query_overlap_path = output_dir / "ensemble_query_overlap.csv"
    ensemble_summary_path = output_dir / "ensemble_validation_summary.json"
    ensemble_validation["scored"].to_parquet(ensemble_predictions_path, index=False)
    ensemble_validation["top_holdings"].to_csv(ensemble_top_holdings_path, index=False)
    ensemble_validation["sector_summary"].to_csv(ensemble_sector_exposure_path, index=False)
    ensemble_validation["query_overlap"].to_csv(ensemble_query_overlap_path, index=False)

    summary = {
        "primary_model": {
            "name": primary["name"],
            "artifact_dir": str(primary["artifact_dir"]),
            "label_col": primary["label_col"],
            "feature_count": len(primary["feature_cols"]),
        },
        "challenger_model": {
            "name": challenger["name"],
            "artifact_dir": str(challenger["artifact_dir"]),
            "label_col": challenger["label_col"],
            "feature_count": len(challenger["feature_cols"]),
        },
        "test_data": str(Path(args.test_data)),
        "row_count": int(len(scored)),
        "query_count": int(scored[query_col].nunique()),
        "latest_period": str(pd.Timestamp(latest_date).date()) if latest_date is not None else None,
        "latest_row_count": int(len(latest)),
        "k_values": k_values,
        "metrics": {
            primary["name"]: _metrics_for_labels(scored, query_col, label_cols, primary_pred),
            challenger["name"]: _metrics_for_labels(scored, query_col, label_cols, challenger_pred),
        },
        "ensemble_validation": {
            "selected_method": ensemble_validation["selected"]["method"],
            "selection_reason": ensemble_validation["selected"]["selection_reason"],
            "selection_score": ensemble_validation["selected"]["selection_score"],
            "selected_label_12m_metrics": ensemble_validation["ensemble_metrics"]
            .get(ensemble_validation["selected"]["method"], {})
            .get("label_12m_excess", {}),
            "method_columns": ensemble_validation["method_columns"],
        },
        "latest_prediction_overlap": latest_overlap,
        "average_query_overlap": overlap_by_k,
        "outputs": {
            "predictions": str(output_dir / "model_comparison_predictions.parquet"),
            "latest_sector_exposure": str(output_dir / "latest_sector_exposure.csv"),
            "latest_top_holdings": str(output_dir / "latest_top_holdings.csv"),
            "query_overlap": str(output_dir / "query_overlap.csv"),
            "ensemble_predictions": str(ensemble_predictions_path),
            "ensemble_validation_summary": str(ensemble_summary_path),
            "ensemble_latest_top_holdings": str(ensemble_top_holdings_path),
            "ensemble_latest_sector_exposure": str(ensemble_sector_exposure_path),
            "ensemble_query_overlap": str(ensemble_query_overlap_path),
            "summary": str(output_dir / "comparison_summary.json"),
        },
        "note": (
            "If the test parquet is part of the final full-history training parquet, "
            "metrics are diagnostic comparisons rather than fresh out-of-sample evidence."
        ),
    }
    ensemble_summary = {
        "primary_model": summary["primary_model"],
        "challenger_model": summary["challenger_model"],
        "test_data": summary["test_data"],
        "row_count": summary["row_count"],
        "query_count": summary["query_count"],
        "latest_period": summary["latest_period"],
        "latest_row_count": summary["latest_row_count"],
        "k_values": k_values,
        "label_cols": label_cols,
        "source_metrics": ensemble_validation["source_metrics"],
        "ensemble_metrics": ensemble_validation["ensemble_metrics"],
        "selected_method": ensemble_validation["selected"]["method"],
        "selection_reason": ensemble_validation["selected"]["selection_reason"],
        "selection_score": ensemble_validation["selected"]["selection_score"],
        "method_columns": ensemble_validation["method_columns"],
        "outputs": {
            "ensemble_predictions": str(ensemble_predictions_path),
            "ensemble_latest_top_holdings": str(ensemble_top_holdings_path),
            "ensemble_latest_sector_exposure": str(ensemble_sector_exposure_path),
            "ensemble_query_overlap": str(ensemble_query_overlap_path),
            "ensemble_validation_summary": str(ensemble_summary_path),
        },
        "note": (
            "This validation is diagnostic if the comparison panel is included in the "
            "final full-history training data."
        ),
    }
    ensemble_summary_path.write_text(
        json.dumps(ensemble_summary, indent=2, default=_json_default),
        encoding="utf-8",
    )
    (output_dir / "comparison_summary.json").write_text(
        json.dumps(summary, indent=2, default=_json_default),
        encoding="utf-8",
    )
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compare two final LambdaMART model bundles.")
    parser.add_argument("--primary-artifact-dir", default=DEFAULT_PRIMARY_ARTIFACT_DIR)
    parser.add_argument("--challenger-artifact-dir", default=DEFAULT_CHALLENGER_ARTIFACT_DIR)
    parser.add_argument("--primary-name", default="main_12m")
    parser.add_argument("--challenger-name", default="challenger_blended")
    parser.add_argument("--test-data", default=DEFAULT_TEST_DATA)
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--k-values", default="5,10", help="Comma-separated top-k values to compare")
    parser.add_argument("--id-col", default="ticker", help="Security identifier column")
    parser.add_argument("--evaluation-label-cols", default=DEFAULT_EVALUATION_LABEL_COLS)
    parser.add_argument(
        "--cross-sectional-preprocess",
        choices=("none", "zscore", "robust_zscore", "rank"),
        default="",
        help="Optional preprocessing override; defaults to each model manifest",
    )
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    summary = compare_final_models(args)
    print("Final LambdaMART model comparison completed.")
    print(f"  rows: {summary['row_count']}")
    print(f"  queries: {summary['query_count']}")
    print(f"  latest_period: {summary['latest_period']}")
    for key, values in summary["latest_prediction_overlap"].items():
        print(
            f"  {key}: overlap={values['overlap_count']}/{values['k']} "
            f"jaccard={values['jaccard']:.3f}"
        )
    ensemble = summary["ensemble_validation"]
    print(f"  selected_ensemble_method: {ensemble['selected_method']}")
    print(f"  ensemble_selection_score: {ensemble['selection_score']:.6f}")
    print(f"  ensemble_selection_reason: {ensemble['selection_reason']}")
    metrics = ensemble.get("selected_label_12m_metrics", {})
    if metrics:
        print(
            "  selected_label_12m: "
            f"rank_ic={metrics.get('rank_ic', 0.0):.6f} "
            f"ndcg@5={metrics.get('ndcg@5', 0.0):.6f} "
            f"long_short_spread@5={metrics.get('long_short_spread@5', 0.0):.6f}"
        )
    print(f"  summary: {summary['outputs']['summary']}")
    print(f"  sector_exposure: {summary['outputs']['latest_sector_exposure']}")
    print(f"  top_holdings: {summary['outputs']['latest_top_holdings']}")
    print(f"  ensemble_summary: {summary['outputs']['ensemble_validation_summary']}")
    print(f"  ensemble_predictions: {summary['outputs']['ensemble_predictions']}")


if __name__ == "__main__":
    main()
