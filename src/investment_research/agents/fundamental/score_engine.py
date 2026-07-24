"""Peer-relative deterministic scoring for fundamental features."""

from __future__ import annotations

from statistics import median
from typing import Any, Dict, Iterable, List, Tuple

from investment_research.config.fundamental import (
    DIMENSION_METRICS,
    DIMENSION_WEIGHTS,
    LOWER_IS_BETTER_METRICS,
    MIN_DIMENSION_METRIC_RATIO,
    MIN_SECTOR_PEER_COUNT,
)


def _percentile_scores(values_by_ticker: List[Tuple[str, float]], reverse: bool = False) -> Dict[str, float]:
    sorted_pairs = sorted(values_by_ticker, key=lambda item: item[1], reverse=reverse)
    total = len(sorted_pairs)
    result: Dict[str, float] = {}
    for rank, (ticker, _value) in enumerate(sorted_pairs, start=1):
        result[ticker] = round((rank / total) * 10.0, 4)
    return result


def _quantile(values: List[float], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(round((len(ordered) - 1) * quantile))))
    return ordered[index]


def _peer_groups(features: List[Dict[str, Any]]) -> Dict[str, Tuple[str, ...]]:
    sector_counts: Dict[Tuple[str, str], int] = {}
    for row in features:
        if row["eligibility_status"] != "ELIGIBLE":
            continue
        key = (row["market"], row["sector"])
        sector_counts[key] = sector_counts.get(key, 0) + 1

    peers: Dict[str, Tuple[str, ...]] = {}
    for row in features:
        sector_key = (row["market"], row["sector"])
        if sector_counts.get(sector_key, 0) >= MIN_SECTOR_PEER_COUNT:
            peers[row["ticker"]] = ("sector", row["market"], row["sector"])
        else:
            peers[row["ticker"]] = ("market", row["market"])
    return peers


def score_feature_rows(features: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = [dict(row) for row in features]
    peer_groups = _peer_groups(rows)

    group_members: Dict[Tuple[str, ...], List[Dict[str, Any]]] = {}
    for row in rows:
        group_members.setdefault(peer_groups[row["ticker"]], []).append(row)

    for row in rows:
        group_key = peer_groups[row["ticker"]]
        row["peer_group_type"] = group_key[0]
        row["peer_group_label"] = group_key[-1]
        row["peer_count"] = sum(
            member["eligibility_status"] == "ELIGIBLE"
            for member in group_members[group_key]
        )
        row["metric_scores"] = {}
        row["peer_medians"] = {}
        row["peer_p80"] = {}
        row["dimension_scores"] = {}
        row["usable_dimensions"] = []

    for metric in {metric for metrics in DIMENSION_METRICS.values() for metric in metrics}:
        for group_key, members in group_members.items():
            eligible_values = [
                (member["ticker"], float(member[metric]))
                for member in members
                if member["eligibility_status"] == "ELIGIBLE" and member.get(metric) is not None
            ]
            if not eligible_values:
                continue
            scores = _percentile_scores(
                eligible_values,
                reverse=metric not in LOWER_IS_BETTER_METRICS,
            )
            metric_values = [value for _ticker, value in eligible_values]
            metric_median = float(median(metric_values))
            metric_p80 = float(_quantile(metric_values, 0.8))
            for member in members:
                member["peer_medians"][metric] = metric_median
                member["peer_p80"][metric] = metric_p80
                if member["ticker"] in scores:
                    member["metric_scores"][metric] = scores[member["ticker"]]

    for row in rows:
        for dimension, metrics in DIMENSION_METRICS.items():
            available_scores = [row["metric_scores"].get(metric) for metric in metrics if row["metric_scores"].get(metric) is not None]
            available_scores = [value for value in available_scores if value is not None]
            minimum_required = max(1, int(len(metrics) * MIN_DIMENSION_METRIC_RATIO + 0.999))
            raw_score = round(sum(available_scores) / len(available_scores), 4) if available_scores else 0.0
            row["dimension_scores"][dimension] = raw_score
            if len(available_scores) >= minimum_required and row["eligibility_status"] == "ELIGIBLE":
                row["usable_dimensions"].append(dimension)

        if row["usable_dimensions"]:
            total_weight = sum(DIMENSION_WEIGHTS[name] for name in row["usable_dimensions"])
            contributions = {}
            weighted_composite = 0.0
            for name in row["usable_dimensions"]:
                normalized_weight = DIMENSION_WEIGHTS[name] / total_weight
                contribution = row["dimension_scores"][name] * normalized_weight * 10.0
                contributions[name] = round(contribution, 4)
                weighted_composite += row["dimension_scores"][name] * normalized_weight
            row["dimension_contributions"] = contributions
            row["weighted_composite"] = round(weighted_composite, 4)
            row["alpha_score"] = round(weighted_composite * 10.0, 2)
        else:
            row["dimension_contributions"] = {}
            row["weighted_composite"] = 0.0
            row["alpha_score"] = 0.0

        row["raw_quality_score"] = row["dimension_scores"].get("quality", 0.0)
        row["raw_growth_score"] = row["dimension_scores"].get("growth", 0.0)
        row["raw_safety_score"] = row["dimension_scores"].get("safety", 0.0)
        row["raw_valuation_score"] = row["dimension_scores"].get("valuation", 0.0)

    return rows
