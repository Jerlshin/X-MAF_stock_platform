"""Reusable ranking metrics for LambdaMART training and evaluation."""

from __future__ import annotations

import math
from typing import Dict, Iterable, Sequence

import numpy as np
import pandas as pd

from investment_research.models.fundamental.lambdamart_common import make_query_relevance_labels


def _as_float_array(values: Sequence[float]) -> np.ndarray:
    return np.asarray(list(values), dtype=float)


def dcg_at_k(relevance: Sequence[float], scores: Sequence[float], k: int) -> float:
    """Compute DCG@k for one query."""
    rel = _as_float_array(relevance)
    pred = _as_float_array(scores)
    if rel.size == 0:
        return 0.0
    order = np.argsort(-pred)[: max(1, min(k, rel.size))]
    ranked = rel[order]
    discounts = 1.0 / np.log2(np.arange(2, ranked.size + 2))
    gains = np.power(2.0, ranked) - 1.0
    return float(np.sum(gains * discounts))


def ndcg_at_k(
    labels: Sequence[float],
    scores: Sequence[float],
    k: int,
    relevance_bins: int | None = 5,
) -> float:
    """Compute NDCG@k from continuous labels using query-local relevance grades."""
    relevance = make_query_relevance_labels(labels, relevance_bins=relevance_bins)
    ideal = dcg_at_k(relevance, relevance, k)
    if ideal <= 0:
        return 0.0
    return dcg_at_k(relevance, scores, k) / ideal


def precision_at_k_binary(labels: Sequence[float], scores: Sequence[float], k: int) -> float:
    """Fraction of positive labels among the top-k predictions for one query."""
    y_true = _as_float_array(labels)
    pred = _as_float_array(scores)
    if y_true.size == 0:
        return 0.0
    limit = max(1, min(k, y_true.size))
    order = np.argsort(-pred)[:limit]
    return float(np.mean(y_true[order] > 0))


def top_k_mean_label(labels: Sequence[float], scores: Sequence[float], k: int) -> float:
    """Mean forward label among the top-k predicted names."""
    y_true = _as_float_array(labels)
    pred = _as_float_array(scores)
    if y_true.size == 0:
        return 0.0
    limit = max(1, min(k, y_true.size))
    order = np.argsort(-pred)[:limit]
    return float(np.mean(y_true[order]))


def bottom_k_mean_label(labels: Sequence[float], scores: Sequence[float], k: int) -> float:
    """Mean forward label among the bottom-k predicted names."""
    y_true = _as_float_array(labels)
    pred = _as_float_array(scores)
    if y_true.size == 0:
        return 0.0
    limit = max(1, min(k, y_true.size))
    order = np.argsort(pred)[:limit]
    return float(np.mean(y_true[order]))


def long_short_spread_at_k(labels: Sequence[float], scores: Sequence[float], k: int) -> float:
    """Top-k mean label minus bottom-k mean label for one query."""
    return top_k_mean_label(labels, scores, k) - bottom_k_mean_label(labels, scores, k)


def spearman_rank_correlation(labels: Sequence[float], scores: Sequence[float]) -> float:
    """Spearman correlation without a scipy dependency."""
    if len(labels) < 2:
        return 0.0
    rank_true = pd.Series(labels, dtype=float).rank(method="average").to_numpy(dtype=float)
    rank_pred = pd.Series(scores, dtype=float).rank(method="average").to_numpy(dtype=float)
    if np.std(rank_true) == 0 or np.std(rank_pred) == 0:
        return 0.0
    return float(np.corrcoef(rank_true, rank_pred)[0, 1])


def evaluate_ranking_frame(
    df: pd.DataFrame,
    prediction_col: str = "prediction",
    label_col: str = "label_12m_excess",
    query_col: str = "query_id",
    binary_label_col: str = "label_outperform",
    ks: Iterable[int] = (1, 3, 5, 10),
    relevance_bins: int | None = 5,
) -> Dict[str, float]:
    """Aggregate ranking metrics across all ranking groups in a prediction frame."""
    ks = tuple(sorted({int(k) for k in ks if int(k) > 0}))
    if df.empty:
        result = {"query_count": 0}
        for k in ks:
            result[f"ndcg@{k}"] = 0.0
            result[f"precision@{k}"] = 0.0
            result[f"top_mean@{k}"] = 0.0
            result[f"top_k_mean_label@{k}"] = 0.0
            result[f"long_short_spread@{k}"] = 0.0
        result["spearman"] = 0.0
        result["rank_ic"] = 0.0
        return result

    grouped = df.groupby(query_col, sort=False)
    per_query = []
    for _, group in grouped:
        labels = group[label_col].to_numpy(dtype=float)
        preds = group[prediction_col].to_numpy(dtype=float)
        binary_labels = (
            group[binary_label_col].to_numpy(dtype=float)
            if binary_label_col in group.columns
            else (labels > 0).astype(float)
        )
        rank_ic = spearman_rank_correlation(labels, preds)
        query_metrics = {"spearman": rank_ic, "rank_ic": rank_ic}
        for k in ks:
            query_metrics[f"ndcg@{k}"] = ndcg_at_k(
                labels,
                preds,
                k,
                relevance_bins=relevance_bins,
            )
            query_metrics[f"precision@{k}"] = precision_at_k_binary(binary_labels, preds, k)
            top_mean = top_k_mean_label(labels, preds, k)
            query_metrics[f"top_mean@{k}"] = top_mean
            query_metrics[f"top_k_mean_label@{k}"] = top_mean
            query_metrics[f"long_short_spread@{k}"] = long_short_spread_at_k(labels, preds, k)
        per_query.append(query_metrics)

    metrics_df = pd.DataFrame(per_query)
    results = {"query_count": int(metrics_df.shape[0])}
    for column in metrics_df.columns:
        value = float(metrics_df[column].mean()) if not metrics_df.empty else 0.0
        if math.isnan(value):
            value = 0.0
        results[column] = round(value, 6)
    return results
