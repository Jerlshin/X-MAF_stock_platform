"""Bounded, auditable evidence and agreement confidence assessment."""

from __future__ import annotations

import math
import statistics
from typing import Any

from investment_research.data.fundamental.interim_overlay import (
    BASIS_ANNUAL,
    BASIS_INTERIM,
    INTERIM_BASIS_CONFIDENCE_FACTOR,
)
from investment_research.orchestration.combiner.schemas import (
    ConfidenceAssessment,
    ConfidenceComponent,
)
from investment_research.orchestration.run_manifest import CONFIDENCE_POLICY_VERSION


def _field(payload: Any, name: str, default: Any = None) -> Any:
    if payload is None:
        return default
    if isinstance(payload, dict):
        return payload.get(name, default)
    return getattr(payload, name, default)


def _bounded(value: Any, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return min(1.0, max(0.0, parsed))


def _component(
    key: str,
    label: str,
    weight: float,
    score: float,
    status: str,
    reason: str,
    *,
    kind: str = "weighted",
) -> ConfidenceComponent:
    return ConfidenceComponent(
        key=key,
        label=label,
        weight=weight,
        score=_bounded(score),
        contribution=weight * _bounded(score),
        status=status,
        reason=reason,
        kind=kind,
    )


def _data_quality(fundamental: Any) -> tuple[float, str, str]:
    raw = _field(fundamental, "data_quality_score")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.0, "unknown", "Fundamental data-quality score is unavailable."
    if not 0.0 <= value <= 100.0:
        return 0.0, "invalid", "Fundamental data-quality score violates the 0-100 contract."
    score = value / 100.0
    return score, f"{value:.1f}/100", "Statement completeness and source quality."


def _freshness(fundamental: Any) -> tuple[float, str, str]:
    """Score the age of the statement that was actually scored.

    When a company's annual filing is stale but fresher quarterly statements
    are available, the fetcher builds an interim (TTM) overlay and records the
    effective age here. That view earns most, but deliberately not all, of the
    freshness credit an audited annual statement would: it is more current
    evidence, not stronger evidence.
    """

    age = _field(fundamental, "effective_statement_age_days")
    if age is None:
        age = _field(fundamental, "annual_statement_age_days")
    if age is None:
        return 0.0, "unknown", "Statement age is unavailable."

    basis = str(_field(fundamental, "statement_basis", BASIS_ANNUAL) or BASIS_ANNUAL)
    age_days = max(0, int(age))
    score = _bounded(1.0 - max(0, age_days - 120) / 365.0)

    if basis == BASIS_INTERIM:
        score = _bounded(score * INTERIM_BASIS_CONFIDENCE_FACTOR)
        annual_age = _field(fundamental, "annual_statement_age_days")
        annual_note = f", annual {int(annual_age)}d" if annual_age is not None else ""
        return (
            score,
            f"{age_days}d (unaudited interim{annual_note})",
            "Interim quarterly results are fresher than the annual filing but "
            "are unaudited, so they earn slightly reduced credit.",
        )
    return score, f"{age_days}d", "Freshness declines after 120 days."


def _peer_quality(fundamental: Any) -> tuple[float, str, str]:
    explicit_quality = str(_field(fundamental, "peer_quality", "") or "").lower()
    peer_type = str(_field(fundamental, "peer_group_type", "unknown") or "unknown").lower()
    peer_label = str(_field(fundamental, "peer_group_label", "unknown") or "unknown")
    peer_count = max(0, int(_field(fundamental, "peer_count", 0) or 0))
    if explicit_quality == "sector_robust":
        score = 1.0
    elif explicit_quality == "sector_thin":
        score = 0.8
    elif explicit_quality == "market_fallback":
        score = 0.5
    elif explicit_quality in {"insufficient", "ineligible"}:
        score = 0.0
    elif peer_type == "sector" and peer_count >= 8:
        score = 1.0
    elif peer_type == "sector" and peer_count >= 5:
        score = 0.8
    elif peer_type in {"market", "market_fallback"} and peer_count >= 10:
        score = 0.5
    else:
        score = 0.25
    return (
        score,
        f"{peer_type}:{peer_label},n={peer_count}",
        "Sector peers are stronger evidence than a market-wide fallback.",
    )


def _sentiment_evidence(sentiment: Any) -> tuple[float, str, str]:
    if sentiment is None:
        return 0.0, "unavailable", "No sentiment evidence was scored."
    modalities = _field(sentiment, "modalities", {}) or {}
    count = 0
    for name in ("news", "social", "transcript"):
        metric = _field(modalities, name)
        try:
            count += max(0, int(_field(metric, "sample_size", 0) or 0))
        except (TypeError, ValueError):
            continue
    score = min(1.0, math.log1p(count) / math.log(41.0)) if count else 0.0
    return score, f"n={count}", "Coverage uses evidence count, not model conviction."


def _model_evidence(
    fundamental: Any,
    ticker_context: dict[str, Any],
) -> tuple[float, str, str]:
    available = _field(fundamental, "model_ensemble_rank") is not None
    available = available or bool(ticker_context.get("model_ticker_available"))
    status = str(ticker_context.get("model_status") or "unavailable")
    if available:
        return 1.0, "active", "A validated model rank is available for this ticker."
    return (
        0.45,
        f"deterministic-only:{status}",
        "The recommendation uses deterministic fundamentals without a model rank.",
    )


def _regime_coverage(regime: Any) -> tuple[float, str, str]:
    value = _field(regime, "subregime_coverage")
    if value is None:
        value = _field(regime, "confidence", 0.0)
    score = _bounded(value)
    return score, f"{score:.2f}", "Fraction of four sub-regimes resolved."


def _ownership_bonus(ownership: Any) -> ConfidenceComponent:
    if ownership is None:
        has_evidence = False
    else:
        explicit = _field(ownership, "has_evidence")
        has_evidence = bool(explicit) if explicit is not None else any(
            _field(ownership, name) is not None
            for name in (
                "promoter_pct",
                "promoter_pledge_pct",
                "net_bulk_deal_flow_30d",
                "insider_net_buy_90d",
            )
        )
    score = 1.0 if has_evidence else 0.0
    return _component(
        "ownership",
        "Filed ownership evidence",
        0.05,
        score,
        "loaded" if has_evidence else "unavailable",
        "Filed ownership evidence adds a bounded bonus when present.",
        kind="bonus",
    )


def score_evidence(
    fundamental: Any,
    sentiment: Any,
    regime: Any,
    ownership: Any,
    ticker_context: dict[str, Any] | None = None,
) -> tuple[float, list[ConfidenceComponent], list[str]]:
    context = dict(ticker_context or {})
    quality = _data_quality(fundamental)
    freshness = _freshness(fundamental)
    peers = _peer_quality(fundamental)
    sentiment_coverage = _sentiment_evidence(sentiment)
    model = _model_evidence(fundamental, context)
    regime_coverage = _regime_coverage(regime)
    components = [
        _component("fundamental_quality", "Fundamental data quality", 0.25, *quality),
        _component("statement_freshness", "Statement freshness", 0.15, *freshness),
        _component("peer_universe", "Peer universe quality", 0.20, *peers),
        _component("sentiment_evidence", "Sentiment evidence", 0.15, *sentiment_coverage),
        _component("model_availability", "Model availability", 0.15, *model),
        _component("regime_coverage", "Regime coverage", 0.10, *regime_coverage),
        _ownership_bonus(ownership),
    ]
    raw_total = sum(component.contribution for component in components)
    evidence = min(1.0, max(0.0, raw_total))
    if raw_total > 1.0:
        components.append(
            ConfidenceComponent(
                key="evidence_cap",
                label="Evidence cap",
                weight=0.0,
                score=1.0,
                contribution=1.0 - raw_total,
                status="applied",
                reason="Caps evidence sufficiency at 1.0.",
                kind="cap",
            )
        )
    losses = [
        (component.weight * (1.0 - component.score), component)
        for component in components
        if component.kind == "weighted"
    ]
    losses.sort(key=lambda item: (-item[0], item[1].key))
    limiting = [
        f"{component.label}: {component.status}"
        for loss, component in losses
        if loss > 1e-12
    ]
    return evidence, components, limiting


def _fundamental_signal(fundamental: Any) -> float | None:
    value = _field(fundamental, "alpha_score")
    try:
        return max(-1.0, min(1.0, (float(value) - 50.0) / 25.0))
    except (TypeError, ValueError):
        return None


def _sentiment_signal(sentiment: Any) -> float | None:
    value = _field(sentiment, "composite_score")
    try:
        return max(-1.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return None


def _regime_signal(regime: Any) -> float | None:
    return {
        "RISK_ON": 0.75,
        "MIXED": 0.0,
        "RISK_OFF": -0.75,
    }.get(str(_field(regime, "overall_regime", "UNKNOWN") or "UNKNOWN").upper())


def _model_signal(fundamental: Any) -> float | None:
    value = _field(fundamental, "model_ensemble_rank")
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed > 1.0:
        parsed /= 100.0
    return max(-1.0, min(1.0, 2.0 * parsed - 1.0))


def score_agreement(
    fundamental: Any,
    sentiment: Any,
    regime: Any,
) -> tuple[float, dict[str, float]]:
    candidates = {
        "fundamental": _fundamental_signal(fundamental),
        "sentiment": _sentiment_signal(sentiment),
        "regime": _regime_signal(regime),
        "model": _model_signal(fundamental),
    }
    signals = {
        name: round(float(value), 12)
        for name, value in candidates.items()
        if value is not None and math.isfinite(float(value))
    }
    if len(signals) < 2:
        return 0.5, signals
    dispersion = statistics.pstdev(signals.values())
    return _bounded(1.0 - dispersion), signals


def assign_confidence_label(evidence: float, agreement: float) -> str:
    e = _bounded(evidence)
    a = _bounded(agreement)
    if e >= 0.90 and a >= 0.80:
        return "very high"
    if e >= 0.80:
        return "low" if a < 0.35 else "moderate" if a < 0.60 else "high"
    if e >= 0.50:
        return "very low" if a < 0.35 else "low" if a < 0.60 else "moderate"
    return "very low" if a < 0.60 else "low"


def legacy_confidence_label(label: str) -> str:
    if label in {"very high", "high"}:
        return "high"
    if label == "moderate":
        return "medium"
    return "low"


def assess_confidence(
    fundamental: Any,
    sentiment: Any,
    regime: Any,
    ownership: Any,
    ticker_context: dict[str, Any] | None = None,
) -> ConfidenceAssessment:
    evidence, components, limiting = score_evidence(
        fundamental,
        sentiment,
        regime,
        ownership,
        ticker_context,
    )
    agreement, signals = score_agreement(fundamental, sentiment, regime)
    return ConfidenceAssessment(
        policy_version=CONFIDENCE_POLICY_VERSION,
        evidence_sufficiency=round(evidence, 12),
        signal_agreement=round(agreement, 12),
        label=assign_confidence_label(evidence, agreement),
        n_signals=len(signals),
        components=components,
        standardized_signals=signals,
        limiting_factors=limiting,
    )
