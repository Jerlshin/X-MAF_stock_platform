"""Shared helpers for LambdaMART dataset preparation and validation."""

from __future__ import annotations

from typing import List

import numpy as np
import pandas as pd


EXCLUDED_FEATURE_COLUMNS = {
    "rebalance_date",
    "ticker",
    "market",
    "sector",
    "benchmark_etf",
    "query_id",
    "query_id_mkt",
    "query_id_sector",
    "label_6m_excess",
    "label_12m_excess",
    "label_outperform",
    "label_drawdown_bkt",
    "label_raw_12m",
}


def infer_feature_columns(df: pd.DataFrame) -> List[str]:
    """Infer trainable feature columns from a LambdaMART dataset."""
    numeric_columns = df.select_dtypes(include=["number", "bool"]).columns.tolist()
    return [
        column
        for column in numeric_columns
        if column not in EXCLUDED_FEATURE_COLUMNS
        and not column.startswith("label_")
    ]


def make_query_relevance_labels(
    labels,
    relevance_bins: int | None = 5,
) -> np.ndarray:
    """
    Convert continuous forward-return labels into query-local relevance grades.

    When `relevance_bins` is provided, the result matches the query-local ordinal
    labels used for XGBoost rank:ndcg training. When it is None, dense ranks are
    used as a fallback for diagnostic-only scenarios.
    """
    series = pd.Series(labels, dtype=float)
    if series.isna().any():
        raise ValueError("Labels contain NaN values and cannot be converted to relevance grades.")

    if relevance_bins is None:
        return series.rank(method="dense", ascending=True).to_numpy(dtype=float) - 1.0

    if relevance_bins < 2:
        raise ValueError("relevance_bins must be at least 2.")

    percentile = series.rank(method="first", pct=True)
    grades = np.floor(percentile.to_numpy(dtype=float) * relevance_bins).astype(int)
    grades = np.clip(grades, 0, relevance_bins - 1)
    return grades.astype(float)


def query_group_sizes(df: pd.DataFrame, query_col: str = "query_id") -> pd.Series:
    """Return the per-query group sizes used by LambdaMART."""
    return df.groupby(query_col, sort=False).size()


def validate_query_integrity(
    df: pd.DataFrame,
    query_col: str = "query_id",
    ticker_col: str = "ticker",
) -> dict:
    """Return a small integrity summary for ranking groups."""
    duplicate_pairs = int(df.duplicated(subset=[query_col, ticker_col]).sum())
    group_sizes = query_group_sizes(df, query_col=query_col)
    return {
        "duplicate_query_ticker_rows": duplicate_pairs,
        "query_count": int(group_sizes.shape[0]),
        "min_query_size": int(group_sizes.min()) if not group_sizes.empty else 0,
        "median_query_size": float(group_sizes.median()) if not group_sizes.empty else 0.0,
        "max_query_size": int(group_sizes.max()) if not group_sizes.empty else 0,
        "singleton_queries": int((group_sizes < 2).sum()) if not group_sizes.empty else 0,
    }
