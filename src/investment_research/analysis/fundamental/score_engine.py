"""Peer-relative deterministic scoring for fundamental features."""

from __future__ import annotations

import json
import math
from statistics import median
from typing import Any, Dict, Iterable, List, Tuple

from investment_research.analysis.fundamental.dimensions import (
    DIMENSION_METRICS,
    DIMENSION_WEIGHTS,
    DISPLAY_ONLY_METRICS,
    LOWER_IS_BETTER_METRICS,
    MIN_DIMENSION_METRIC_RATIO,
    MIN_SECTOR_PEER_COUNT,
)


ROBUST_SECTOR_PEER_COUNT = 15
MIN_MARKET_REFERENCE_COUNT = 10
MIN_ROBUST_CLIP_REFERENCE_COUNT = 40
VALUATION_METRICS = frozenset(DIMENSION_METRICS["valuation"])


def _percentile_scores(
    values_by_ticker: List[Tuple[str, float]],
    descending_sort: bool = False,
) -> Dict[str, float]:
    """Return deterministic 0–10 midrank percentiles.

    Identical values share the average occupied rank. The descending/ascending
    orientation preserves the validated v2 policy; Phase 3 changes only tie
    handling. Tickers make iteration deterministic and never break a tie.
    """

    sorted_pairs = sorted(
        values_by_ticker,
        key=lambda item: (item[1], item[0]),
        reverse=descending_sort,
    )
    total = len(sorted_pairs)
    if not total:
        return {}
    ranks_by_value: dict[float, float] = {}
    index = 0
    while index < total:
        end = index + 1
        value = sorted_pairs[index][1]
        while end < total and sorted_pairs[end][1] == value:
            end += 1
        midrank = ((index + 1) + end) / 2.0
        ranks_by_value[value] = midrank
        index = end
    return {
        ticker: round((ranks_by_value[value] / total) * 10.0, 4)
        for ticker, value in sorted_pairs
    }


def _quantile(values: List[float], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = max(0.0, min(float(len(ordered) - 1), (len(ordered) - 1) * quantile))
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return float(ordered[lower])
    fraction = position - lower
    return float(ordered[lower] + (ordered[upper] - ordered[lower]) * fraction)


def _metric_value(row: dict[str, Any], metric: str) -> tuple[float | None, str]:
    validity = dict(row.get("metric_validity", {}) or {}).get(metric)
    if isinstance(validity, dict) and validity.get("valid") is False:
        return None, str(validity.get("reason") or "Metric failed its validity policy.")
    raw = row.get(metric)
    if raw is None:
        return None, ""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None, "Metric is not numeric."
    if not math.isfinite(value):
        return None, "Metric is not finite."
    return value, ""


def _deduplicate_rows(features: Iterable[Dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep one deterministic ticker/as-of row and sort the scoring universe."""

    selected: dict[tuple[str, str], tuple[tuple[str, str, str], dict[str, Any]]] = {}
    for raw in features:
        row = dict(raw)
        identity = (
            str(row.get("market", "")).strip().upper(),
            str(row.get("ticker", "")).strip().upper(),
        )
        rank = (
            str(row.get("as_of_date", "")),
            str(row.get("fiscal_period_end", "")),
            json.dumps(row, default=str, sort_keys=True, separators=(",", ":")),
        )
        previous = selected.get(identity)
        if previous is None or rank > previous[0]:
            row["market"], row["ticker"] = identity
            selected[identity] = (rank, row)
    return [selected[key][1] for key in sorted(selected)]


def _group_metadata(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    sector_counts: dict[tuple[str, str], int] = {}
    market_counts: dict[str, int] = {}
    for row in rows:
        if row.get("eligibility_status") != "ELIGIBLE":
            continue
        market = str(row.get("market", ""))
        sector = str(row.get("sector", ""))
        sector_counts[(market, sector)] = sector_counts.get((market, sector), 0) + 1
        market_counts[market] = market_counts.get(market, 0) + 1

    metadata: dict[str, dict[str, Any]] = {}
    for row in rows:
        ticker = str(row["ticker"])
        market = str(row.get("market", ""))
        sector = str(row.get("sector", ""))
        sector_count = sector_counts.get((market, sector), 0)
        market_count = market_counts.get(market, 0)
        if row.get("eligibility_status") != "ELIGIBLE":
            quality = "ineligible"
            group_key = ("market", market)
        elif market_count < MIN_MARKET_REFERENCE_COUNT:
            quality = "insufficient"
            group_key = ("market", market)
        elif sector_count >= ROBUST_SECTOR_PEER_COUNT:
            quality = "sector_robust"
            group_key = ("sector", market, sector)
        elif sector_count >= MIN_SECTOR_PEER_COUNT:
            quality = "sector_thin"
            group_key = ("sector", market, sector)
        else:
            quality = "market_fallback"
            group_key = ("market", market)
        metadata[ticker] = {
            "quality": quality,
            "group_key": group_key,
            "sector_count": sector_count,
            "market_count": market_count,
        }
    return metadata


def _reference_members(
    rows: list[dict[str, Any]],
    group_key: tuple[str, ...],
) -> list[dict[str, Any]]:
    if group_key[0] == "sector":
        _kind, market, sector = group_key
        return [
            row
            for row in rows
            if row.get("eligibility_status") == "ELIGIBLE"
            and row.get("market") == market
            and row.get("sector") == sector
        ]
    _kind, market = group_key
    # The market reference deliberately includes stocks that themselves qualify
    # for robust sector groups. Selected group and reference membership are
    # separate concepts.
    return [
        row
        for row in rows
        if row.get("eligibility_status") == "ELIGIBLE"
        and row.get("market") == market
    ]


def score_feature_rows(
    features: Iterable[Dict[str, Any]],
    *,
    invert_metric_direction_for_validation: bool = False,
) -> List[Dict[str, Any]]:
    rows = _deduplicate_rows(features)
    group_metadata = _group_metadata(rows)

    for row in rows:
        meta = group_metadata[row["ticker"]]
        group_key = meta["group_key"]
        reference = _reference_members(rows, group_key)
        quality = meta["quality"]
        row["peer_quality"] = quality
        row["peer_group_type"] = (
            "sector" if quality in {"sector_robust", "sector_thin"} else quality
        )
        row["peer_group_label"] = group_key[-1]
        row["peer_count"] = len(reference)
        row["peer_reference_tickers"] = sorted(member["ticker"] for member in reference)
        row["metric_scores"] = {}
        row["peer_medians"] = {}
        row["peer_p80"] = {}
        row["dimension_scores"] = {}
        row["usable_dimensions"] = []
        row["suppressed_dimensions"] = {}
        row["suppressed_metrics"] = {}
        row["suppressed_metrics"].update(DISPLAY_ONLY_METRICS)
        row["dimension_weights"] = {}
        row["metric_clipping"] = {}
        if quality in {"sector_thin", "market_fallback"}:
            row["suppressed_dimensions"]["valuation"] = (
                "Valuation ranking requires a robust same-sector reference group."
            )
        if quality == "insufficient":
            row["suppressed_dimensions"]["all"] = (
                f"Only {len(reference)} eligible market references were available; "
                f"at least {MIN_MARKET_REFERENCE_COUNT} are required."
            )
            row["eligibility_status"] = "INSUFFICIENT_PEERS"
            reasons = list(row.get("eligibility_reasons", []) or [])
            if row["suppressed_dimensions"]["all"] not in reasons:
                reasons.append(row["suppressed_dimensions"]["all"])
            row["eligibility_reasons"] = reasons

    metric_names = {metric for metrics in DIMENSION_METRICS.values() for metric in metrics}
    distribution_cache: dict[
        tuple[tuple[str, ...], str],
        tuple[dict[str, float], float, float, dict[str, Any]],
    ] = {}
    for metric in metric_names:
        for row in rows:
            if row.get("eligibility_status") != "ELIGIBLE":
                continue
            if metric in VALUATION_METRICS and row["peer_quality"] != "sector_robust":
                continue
            group_key = tuple(group_metadata[row["ticker"]]["group_key"])
            cache_key = (group_key, metric)
            if cache_key not in distribution_cache:
                reference = _reference_members(rows, group_key)
                eligible_values: list[tuple[str, float]] = []
                for member in reference:
                    value, reason = _metric_value(member, metric)
                    if reason:
                        member["suppressed_metrics"][metric] = reason
                    if value is not None:
                        eligible_values.append((member["ticker"], value))
                if not eligible_values:
                    distribution_cache[cache_key] = ({}, 0.0, 0.0, {})
                else:
                    clipping: dict[str, Any] = {}
                    scoring_values = list(eligible_values)
                    if len(eligible_values) >= MIN_ROBUST_CLIP_REFERENCE_COUNT:
                        raw_values = [value for _ticker, value in eligible_values]
                        lower = _quantile(raw_values, 0.01)
                        upper = _quantile(raw_values, 0.99)
                        scoring_values = [
                            (ticker, min(upper, max(lower, value)))
                            for ticker, value in eligible_values
                        ]
                        clipping = {
                            "method": "p01_p99",
                            "reference_count": len(eligible_values),
                            "lower": lower,
                            "upper": upper,
                        }
                    scores = _percentile_scores(
                        scoring_values,
                        descending_sort=(metric not in LOWER_IS_BETTER_METRICS)
                        != invert_metric_direction_for_validation,
                    )
                    values = [value for _ticker, value in eligible_values]
                    distribution_cache[cache_key] = (
                        scores,
                        float(median(values)),
                        float(_quantile(values, 0.8)),
                        clipping,
                    )
            scores, metric_median, metric_p80, clipping = distribution_cache[cache_key]
            if scores:
                row["peer_medians"][metric] = metric_median
                row["peer_p80"][metric] = metric_p80
                if row["ticker"] in scores:
                    row["metric_scores"][metric] = scores[row["ticker"]]
                    raw_value, _reason = _metric_value(row, metric)
                    if (
                        clipping
                        and raw_value is not None
                        and (raw_value < clipping["lower"] or raw_value > clipping["upper"])
                    ):
                        row["metric_clipping"][metric] = {
                            **clipping,
                            "raw_value": raw_value,
                            "scoring_value": min(
                                clipping["upper"], max(clipping["lower"], raw_value)
                            ),
                        }

    for row in rows:
        for dimension, metrics in DIMENSION_METRICS.items():
            if dimension in row["suppressed_dimensions"] or "all" in row["suppressed_dimensions"]:
                row["dimension_scores"][dimension] = 0.0
                continue
            available_scores = [
                row["metric_scores"].get(metric)
                for metric in metrics
                if row["metric_scores"].get(metric) is not None
            ]
            minimum_required = max(
                1,
                int(len(metrics) * MIN_DIMENSION_METRIC_RATIO + 0.999),
            )
            raw_score = (
                round(sum(available_scores) / len(available_scores), 4)
                if available_scores
                else 0.0
            )
            row["dimension_scores"][dimension] = raw_score
            if (
                len(available_scores) >= minimum_required
                and row.get("eligibility_status") == "ELIGIBLE"
            ):
                row["usable_dimensions"].append(dimension)
            elif dimension not in row["suppressed_dimensions"]:
                row["suppressed_dimensions"][dimension] = (
                    f"Only {len(available_scores)}/{len(metrics)} valid metrics were available; "
                    f"at least {minimum_required} are required."
                )

        if row["usable_dimensions"]:
            total_weight = sum(DIMENSION_WEIGHTS[name] for name in row["usable_dimensions"])
            ordered_dimensions = list(row["usable_dimensions"])
            normalized_weights = {
                name: DIMENSION_WEIGHTS[name] / total_weight
                for name in ordered_dimensions
            }
            # Make the serialized reconciliation exact despite binary floats.
            last = ordered_dimensions[-1]
            normalized_weights[last] = 1.0 - sum(
                normalized_weights[name] for name in ordered_dimensions[:-1]
            )
            row["dimension_weights"] = normalized_weights
            contributions: dict[str, float] = {}
            weighted_composite = 0.0
            for name in ordered_dimensions:
                normalized_weight = normalized_weights[name]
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


__all__ = [
    "MIN_MARKET_REFERENCE_COUNT",
    "MIN_ROBUST_CLIP_REFERENCE_COUNT",
    "ROBUST_SECTOR_PEER_COUNT",
    "score_feature_rows",
]
