"""Validate fundamental-rank-v3 on the stored India PIT labelled panel."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from investment_research.analysis.fundamental.score_engine import score_feature_rows
from investment_research.analysis.fundamental.dimensions import (
    DIMENSION_METRICS,
    DIMENSION_WEIGHTS,
    LOWER_IS_BETTER_METRICS,
    MIN_DIMENSION_METRIC_RATIO,
    MIN_SECTOR_PEER_COUNT,
)


MAPPINGS = {
    "revenue_cagr_3y": "revenue_cagr",
    "fcf_cagr_3y": "fcf_growth",
    "ocf_to_ebitda": "ocf_ebitda",
}

PHASE2_DIMENSION_METRICS = {
    **DIMENSION_METRICS,
    "growth": ["revenue_cagr_3y", "fcf_cagr_3y", "revenue_acceleration"],
}
ROBUST_SECTOR_PEER_COUNT = 15
MIN_MARKET_REFERENCE_COUNT = 10
RANK_IC_MATERIALITY_TOLERANCE = 0.01
RETURN_SPREAD_MATERIALITY_TOLERANCE = 0.02
DRAWDOWN_BUCKET_MATERIALITY_TOLERANCE = 0.10


def _rows(frame: pd.DataFrame) -> list[dict[str, Any]]:
    metric_names = {
        metric for values in PHASE2_DIMENSION_METRICS.values() for metric in values
    }
    rows: list[dict[str, Any]] = []
    for record in frame.to_dict(orient="records"):
        row = {
            "ticker": str(record["ticker"]),
            "market": "INDIA",
            "currency": str(record.get("currency") or "INR"),
            "sector": str(record.get("sector") or "Sector not classified"),
            "industry": str(record.get("industry") or "Industry not classified"),
            "as_of_date": str(record["rebalance_date"])[:10],
            "fiscal_period_end": str(record.get("fiscal_period_end") or "")[:10],
            "eligibility_status": "ELIGIBLE",
            "eligibility_reasons": [],
            "data_quality_score": 100.0,
            "source_freshness": {},
            "metric_validity": {},
        }
        for metric in metric_names:
            raw = record.get(MAPPINGS.get(metric, metric))
            try:
                value = float(raw)
            except (TypeError, ValueError):
                value = np.nan
            row[metric] = value if np.isfinite(value) else None
        rows.append(row)
    return rows


def _phase2_scores(source_rows: list[dict[str, Any]]) -> dict[str, float]:
    """Reproduce the promoted Phase 2 policy for an honest Phase 3 delta gate."""

    rows = [dict(row) for row in source_rows]
    sector_counts: dict[tuple[str, str], int] = {}
    market_counts: dict[str, int] = {}
    for row in rows:
        if row["eligibility_status"] != "ELIGIBLE":
            continue
        market = str(row["market"])
        sector = str(row["sector"])
        sector_counts[(market, sector)] = sector_counts.get((market, sector), 0) + 1
        market_counts[market] = market_counts.get(market, 0) + 1

    def group(row: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
        market = str(row["market"])
        sector = str(row["sector"])
        sector_count = sector_counts.get((market, sector), 0)
        if market_counts.get(market, 0) < MIN_MARKET_REFERENCE_COUNT:
            return "insufficient", ("market", market)
        if sector_count >= ROBUST_SECTOR_PEER_COUNT:
            return "sector_robust", ("sector", market, sector)
        if sector_count >= MIN_SECTOR_PEER_COUNT:
            return "sector_thin", ("sector", market, sector)
        return "market_fallback", ("market", market)

    def references(key: tuple[str, ...]) -> list[dict[str, Any]]:
        if key[0] == "sector":
            return [
                row
                for row in rows
                if row["eligibility_status"] == "ELIGIBLE"
                and row["market"] == key[1]
                and row["sector"] == key[2]
            ]
        return [
            row
            for row in rows
            if row["eligibility_status"] == "ELIGIBLE" and row["market"] == key[1]
        ]

    meta = {str(row["ticker"]): group(row) for row in rows}
    metric_scores: dict[str, dict[str, float]] = {
        str(row["ticker"]): {} for row in rows
    }
    metrics = {
        metric for values in PHASE2_DIMENSION_METRICS.values() for metric in values
    }
    cache: dict[tuple[tuple[str, ...], str], dict[str, float]] = {}
    for row in rows:
        ticker = str(row["ticker"])
        quality, key = meta[ticker]
        if quality == "insufficient":
            continue
        for metric in metrics:
            if metric in PHASE2_DIMENSION_METRICS["valuation"] and quality != "sector_robust":
                continue
            cache_key = (key, metric)
            if cache_key not in cache:
                values: list[tuple[str, float]] = []
                for member in references(key):
                    try:
                        value = float(member.get(metric))
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(value):
                        values.append((str(member["ticker"]), value))
                ordered = sorted(
                    values,
                    key=lambda item: item[1],
                    reverse=metric not in LOWER_IS_BETTER_METRICS,
                )
                count = len(ordered)
                cache[cache_key] = {
                    member_ticker: round(rank / count * 10.0, 4)
                    for rank, (member_ticker, _value) in enumerate(ordered, start=1)
                }
            score = cache[cache_key].get(ticker)
            if score is not None:
                metric_scores[ticker][metric] = score

    result: dict[str, float] = {}
    for row in rows:
        ticker = str(row["ticker"])
        quality, _key = meta[ticker]
        usable: dict[str, float] = {}
        if quality != "insufficient":
            for dimension, dimension_metrics in PHASE2_DIMENSION_METRICS.items():
                if dimension == "valuation" and quality != "sector_robust":
                    continue
                values = [
                    metric_scores[ticker][metric]
                    for metric in dimension_metrics
                    if metric in metric_scores[ticker]
                ]
                minimum = max(
                    1, math.ceil(len(dimension_metrics) * MIN_DIMENSION_METRIC_RATIO)
                )
                if len(values) >= minimum:
                    usable[dimension] = sum(values) / len(values)
        if not usable:
            result[ticker] = 0.0
            continue
        total_weight = sum(DIMENSION_WEIGHTS[name] for name in usable)
        result[ticker] = round(
            sum(
                usable[name] * DIMENSION_WEIGHTS[name] / total_weight
                for name in usable
            )
            * 10.0,
            2,
        )
    return result


def _period_result(frame: pd.DataFrame) -> dict[str, Any] | None:
    rows = _rows(frame)
    current = score_feature_rows(rows)
    inverted = score_feature_rows(rows, invert_metric_direction_for_validation=True)
    current_scores = {row["ticker"]: row["alpha_score"] for row in current}
    inverted_scores = {row["ticker"]: row["alpha_score"] for row in inverted}
    phase2_scores = _phase2_scores(rows)
    measured = frame[[
        "ticker",
        "label_12m_excess_sector_demeaned",
        "label_drawdown_bkt",
    ]].copy()
    measured["v3_score"] = measured["ticker"].map(current_scores)
    measured["phase2_score"] = measured["ticker"].map(phase2_scores)
    measured["inverted_score"] = measured["ticker"].map(inverted_scores)
    measured = measured.replace([np.inf, -np.inf], np.nan).dropna()
    if len(measured) < 30:
        return None

    def metrics(score_column: str) -> dict[str, float]:
        ordered = measured.sort_values(score_column)
        quartile = max(1, len(ordered) // 4)
        bottom = ordered.head(quartile)
        top = ordered.tail(quartile)
        return {
            "rank_ic": float(
                measured[score_column].corr(
                    measured["label_12m_excess_sector_demeaned"], method="spearman"
                )
            ),
            "top_minus_bottom_excess_return": float(
                top["label_12m_excess_sector_demeaned"].mean()
                - bottom["label_12m_excess_sector_demeaned"].mean()
            ),
            "top_minus_bottom_drawdown_bucket": float(
                top["label_drawdown_bkt"].mean() - bottom["label_drawdown_bkt"].mean()
            ),
            "top_drawdown_bucket": float(top["label_drawdown_bkt"].mean()),
        }

    return {
        "rebalance_date": str(frame["rebalance_date"].iloc[0])[:10],
        "observations": len(measured),
        "phase2_policy": metrics("phase2_score"),
        "fundamental_rank_v3": metrics("v3_score"),
        "direction_inverted_counterfactual": metrics("inverted_score"),
    }


def validate(panel_dir: str | Path) -> dict[str, Any]:
    root = Path(panel_dir)
    files = sorted(root.glob("lambdamart_*.parquet"))
    if not files:
        raise FileNotFoundError(f"No lambdamart_*.parquet files found under {root}")
    frame = pd.concat([pd.read_parquet(path) for path in files], ignore_index=True)
    periods = [
        result
        for _date, group in frame.groupby("rebalance_date", sort=True)
        if (result := _period_result(group)) is not None
    ]
    if not periods:
        raise ValueError("No validation period has at least 30 labelled observations")

    def average(policy: str, metric: str) -> float:
        return float(np.mean([period[policy][metric] for period in periods]))

    phase2_ic = average("phase2_policy", "rank_ic")
    current_ic = average("fundamental_rank_v3", "rank_ic")
    inverted_ic = average("direction_inverted_counterfactual", "rank_ic")
    phase2_spread = average("phase2_policy", "top_minus_bottom_excess_return")
    current_spread = average("fundamental_rank_v3", "top_minus_bottom_excess_return")
    inverted_spread = average(
        "direction_inverted_counterfactual", "top_minus_bottom_excess_return"
    )
    phase2_drawdown = average(
        "phase2_policy", "top_minus_bottom_drawdown_bucket"
    )
    current_drawdown = average(
        "fundamental_rank_v3", "top_minus_bottom_drawdown_bucket"
    )
    inverted_drawdown = average(
        "direction_inverted_counterfactual", "top_minus_bottom_drawdown_bucket"
    )
    phase2_top_drawdown = average("phase2_policy", "top_drawdown_bucket")
    current_top_drawdown = average("fundamental_rank_v3", "top_drawdown_bucket")
    gates = {
        "rank_ic_not_materially_degraded": (
            current_ic >= phase2_ic - RANK_IC_MATERIALITY_TOLERANCE
        ),
        "excess_return_separation_not_materially_degraded": (
            current_spread >= phase2_spread - RETURN_SPREAD_MATERIALITY_TOLERANCE
        ),
        "downside_separation_not_materially_degraded": (
            current_drawdown
            <= phase2_drawdown + DRAWDOWN_BUCKET_MATERIALITY_TOLERANCE
            and current_top_drawdown
            <= phase2_top_drawdown + DRAWDOWN_BUCKET_MATERIALITY_TOLERANCE
        ),
        "direction_stress_rank_ic_better": current_ic >= inverted_ic,
        "direction_stress_return_separation_better": current_spread >= inverted_spread,
    }
    passed = all(gates.values())
    return {
        "policy": "fundamental-rank-v3",
        "panel": str(root.resolve()),
        "period_count": len(periods),
        "label": "label_12m_excess_sector_demeaned",
        "summary": {
            "phase2_policy": {
                "mean_rank_ic": phase2_ic,
                "mean_top_minus_bottom_excess_return": phase2_spread,
                "mean_top_minus_bottom_drawdown_bucket": phase2_drawdown,
                "mean_top_drawdown_bucket": phase2_top_drawdown,
            },
            "fundamental_rank_v3": {
                "mean_rank_ic": current_ic,
                "mean_top_minus_bottom_excess_return": current_spread,
                "mean_top_minus_bottom_drawdown_bucket": current_drawdown,
                "mean_top_drawdown_bucket": current_top_drawdown,
            },
            "direction_inverted_counterfactual": {
                "mean_rank_ic": inverted_ic,
                "mean_top_minus_bottom_excess_return": inverted_spread,
                "mean_top_minus_bottom_drawdown_bucket": inverted_drawdown,
            },
        },
        "materiality_tolerances": {
            "mean_rank_ic": RANK_IC_MATERIALITY_TOLERANCE,
            "mean_top_minus_bottom_excess_return": RETURN_SPREAD_MATERIALITY_TOLERANCE,
            "drawdown_bucket": DRAWDOWN_BUCKET_MATERIALITY_TOLERANCE,
        },
        "gates": gates,
        "passed": passed,
        "periods": periods,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--panel-dir",
        default="../IN_LambdaMart_yfinance_cleaned",
        help="Directory containing labelled India LambdaMART parquet splits.",
    )
    parser.add_argument("--output")
    args = parser.parse_args()
    report = validate(args.panel_dir)
    payload = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).write_text(payload + "\n", encoding="utf-8")
    print(payload)


if __name__ == "__main__":
    main()
