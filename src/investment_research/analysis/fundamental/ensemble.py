"""Blend two model bundles' predictions into candidate ensemble scores.

Cross-sectional by construction: every normalisation happens *within* a
rebalance query, never across dates. Comparing a stock's raw prediction against
one from a different rebalance period would mix two market regimes, so the
group is the unit and a single-member group normalises to 1.0 rather than
dividing by zero.

This is inference, not training — the weights are fixed policy, and the same
code has to run when a report is scored and when the ensemble is validated
offline. It lived in the offline comparison harness, which is why scoring a
stock pulled in the training stack.
"""

from __future__ import annotations

from typing import Dict

import pandas as pd

#: Candidate primary/challenger weightings evaluated when choosing an ensemble.
ENSEMBLE_METHOD_WEIGHTS = {
    "weighted_rank_50_50": (0.5, 0.5),
    "weighted_rank_60_40": (0.6, 0.4),
    "weighted_rank_70_30": (0.7, 0.3),
}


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


__all__ = [
    "ENSEMBLE_METHOD_WEIGHTS",
    "build_ensemble_predictions",
    "rank_normalize_by_query",
    "zscore_by_query",
]
