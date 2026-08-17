"""Explanation, evidence, and output shaping for the fundamental agent."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple

from investment_research.platform.time import utc_now
from investment_research.analysis.fundamental.dimensions import LOWER_IS_BETTER_METRICS
from investment_research.contracts.metric_names import METRIC_DISPLAY_NAMES
from investment_research.contracts.fundamentals import EvidencePoint, FundamentalAgentOutput

MODEL_OUTPUT_FIELDS = (
    "model_score_12m",
    "model_score_blend",
    "model_rank_12m",
    "model_rank_blend",
    "model_ensemble_score",
    "model_ensemble_rank",
    "model_rank_gap",
    "model_consensus_flag",
    "model_disagreement_flag",
    "model_confidence_bucket",
    "model_ensemble_method",
    "model_artifact_versions",
    "model_regime_gate_pass",
)


def _impact_score(metric: str, value: float, peer_median: float) -> float:
    baseline = abs(peer_median) if peer_median not in (None, 0) else 1.0
    if metric in LOWER_IS_BETTER_METRICS:
        return (peer_median - value) / baseline
    return (value - peer_median) / baseline


def _confidence(row: Dict[str, Any]) -> str:
    if row["eligibility_status"] != "ELIGIBLE":
        return "low"

    score = float(row.get("data_quality_score", 0.0))
    usable_dims = len(row.get("usable_dimensions", []))
    score += usable_dims * 6.0

    # Judge freshness on the statement actually scored: an interim overlay can
    # make a company with stale annuals current again.
    freshness = row.get("source_freshness", {})
    age_days = freshness.get("effective_statement_age_days")
    if age_days is None:
        age_days = freshness.get("annual_statement_age_days")
    if isinstance(age_days, int) and age_days > 540:
        return "low"
    if isinstance(age_days, int) and age_days > 365:
        score = min(score - 10.0, 74.0)

    # A market-wide fallback is useful, but it is not the sector-relative
    # comparison the score is designed around. Never label it high confidence.
    confidence_cap = "high" if row.get("peer_quality") == "sector_robust" else "medium"

    if (row.get("revenue_cagr_3y") or 0.0) > 0.10 and (row.get("fcf_conversion") or 0.0) < 0.50:
        score -= 12.0

    if score >= 75.0 and confidence_cap == "high":
        return "high"
    if score >= 50.0:
        return "medium"
    return "low"


def _red_flags(row: Dict[str, Any]) -> List[str]:
    flags = list(row.get("eligibility_reasons", []))
    flags.extend(str(item) for item in row.get("factor_warnings", []) if item)
    if row.get("latest_free_cash_flow") is not None and row["latest_free_cash_flow"] < 0:
        flags.append("Negative free cash flow.")
    if row.get("revenue_cagr_3y") is not None and row["revenue_cagr_3y"] < 0:
        flags.append("Negative 3-year revenue CAGR.")
    debt_to_equity = row.get("debt_to_equity")
    debt_p80 = row.get("peer_p80", {}).get("debt_to_equity")
    if debt_to_equity is not None and debt_p80 is not None and debt_to_equity > debt_p80:
        flags.append("Debt-to-equity is above the peer 80th percentile.")
    if row.get("current_ratio") is not None and row["current_ratio"] < 1.0:
        flags.append("Current ratio is below 1.0.")
    if row.get("accruals") is not None and row["accruals"] > 0.10:
        flags.append("Accruals exceed 10% of average assets; earnings have weak cash backing.")
    if row.get("piotroski_f_score") is not None and row["piotroski_f_score"] <= 3:
        flags.append("Piotroski F-score is 3 or lower.")
    if row.get("altman_z") is not None and row["altman_z"] < 1.81:
        flags.append("Altman Z-score is in the elevated-distress range.")
    if row.get("shares_outstanding_change") is not None and row["shares_outstanding_change"] > 0.05:
        flags.append("Shares outstanding increased by more than 5% year over year.")

    fcf_values = row.get("annual_free_cash_flow_values", [])
    debt_values = row.get("annual_total_debt_values", [])
    if len(fcf_values) >= 2 and len(debt_values) >= 2:
        if fcf_values[0] < fcf_values[-1] and debt_values[0] > debt_values[-1]:
            flags.append("Free cash flow is declining while debt is rising.")
    return flags


def _dimension_drivers(row: Dict[str, Any]) -> List[Tuple[str, float]]:
    ordered = sorted(
        row.get("dimension_contributions", {}).items(),
        key=lambda item: item[1],
        reverse=True,
    )
    return [(name.title(), round(value, 2)) for name, value in ordered[:3]]


def _evidence(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    scored_metrics = []
    for metric, score in row.get("metric_scores", {}).items():
        value = row.get(metric)
        peer_median = row.get("peer_medians", {}).get(metric)
        if value is None or peer_median is None:
            continue
        scored_metrics.append((metric, _impact_score(metric, value, peer_median), value, peer_median))

    positives = sorted((item for item in scored_metrics if item[1] >= 0), key=lambda item: item[1], reverse=True)[:3]
    negatives = sorted((item for item in scored_metrics if item[1] < 0), key=lambda item: item[1])[:2]

    evidence = []
    for metric, delta, value, peer_median in positives + negatives:
        impact = "positive" if delta >= 0 else "negative"
        note = "Better than peer median." if delta >= 0 else "Below peer median."
        evidence.append(
            EvidencePoint(
                metric=METRIC_DISPLAY_NAMES.get(metric, metric),
                value=float(value),
                peer_median=float(peer_median),
                impact=impact,
                note=note,
            ).to_dict()
        )
    return evidence


def build_outputs(scored_rows: Iterable[Dict[str, Any]]) -> List[FundamentalAgentOutput]:
    outputs = []
    # `utcnow()` is deprecated and returns a naive datetime; this is the one
    # clock read left in `analysis/` that did not go through platform/time.
    # `tzinfo=None` is dropped deliberately so the rendered string keeps its
    # exact `...T00:00:00Z` spelling — it is stored in
    # `FundamentalAgentOutput.timestamp` and therefore inside every manifest
    # bundle, so a `+00:00` suffix here would change stored bytes.
    timestamp = utc_now().replace(microsecond=0, tzinfo=None).isoformat() + "Z"
    for row in scored_rows:
        model_fields = {field: row.get(field) for field in MODEL_OUTPUT_FIELDS}
        outputs.append(
            FundamentalAgentOutput(
                ticker=row["ticker"],
                market=row["market"],
                currency=row["currency"],
                as_of_date=row["as_of_date"],
                fiscal_period_end=row["fiscal_period_end"],
                eligibility_status=row["eligibility_status"],
                data_quality_score=float(row.get("data_quality_score", 0.0)),
                timestamp=timestamp,
                alpha_score=float(row.get("alpha_score", 0.0)),
                raw_quality_score=float(row.get("raw_quality_score", 0.0)),
                raw_growth_score=float(row.get("raw_growth_score", 0.0)),
                raw_safety_score=float(row.get("raw_safety_score", 0.0)),
                raw_valuation_score=float(row.get("raw_valuation_score", 0.0)),
                top_drivers=_dimension_drivers(row),
                red_flags=_red_flags(row),
                key_metrics=row.get("key_metrics", {}),
                confidence=_confidence(row),
                peer_group_type=row.get("peer_group_type"),
                peer_group_label=row.get("peer_group_label"),
                peer_count=int(row.get("peer_count", 0)),
                peer_quality=row.get("peer_quality"),
                suppressed_dimensions=dict(row.get("suppressed_dimensions", {}) or {}),
                suppressed_metrics=dict(row.get("suppressed_metrics", {}) or {}),
                dimension_weights=dict(row.get("dimension_weights", {}) or {}),
                annual_statement_age_days=row.get("source_freshness", {}).get(
                    "annual_statement_age_days"
                ),
                effective_statement_age_days=row.get("source_freshness", {}).get(
                    "effective_statement_age_days"
                ),
                statement_basis=str(
                    row.get("source_freshness", {}).get("statement_basis")
                    or "audited_annual"
                ),
                effective_period_end=row.get("source_freshness", {}).get(
                    "effective_period_end"
                ),
                evidence=_evidence(row),
                **model_fields,
            )
        )
    return outputs
