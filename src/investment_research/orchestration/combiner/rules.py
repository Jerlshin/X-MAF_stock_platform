"""Deterministic combination rules for final recommendations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from investment_research.output.fundamental.ranked_view import assign_label


CONFIDENCE_ORDER = ("low", "medium", "high")
BUY_LOWER_HALF_MAX = 57.5
HORIZON_ALIASES = {
    "long": "long_term",
    "longterm": "long_term",
    "long_term": "long_term",
    "long-term": "long_term",
    "long term": "long_term",
    "short": "short_term",
    "shortterm": "short_term",
    "short_term": "short_term",
    "short-term": "short_term",
    "short term": "short_term",
    "swing": "short_term",
    "intraday": "intraday",
    "intra_day": "intraday",
    "intra-day": "intraday",
    "day": "intraday",
    "day_trade": "intraday",
    "day-trade": "intraday",
    "day trading": "intraday",
}


@dataclass
class CombinationDecision:
    ticker: str
    base_label: str
    final_label: str
    alpha_score: float
    combined_score: float
    base_confidence: str
    adjusted_confidence: str
    sentiment_score: float | None
    regime_overall: str
    regime_context: dict[str, str]
    investment_horizon: str = "short_term"
    modifiers: list[str] = field(default_factory=list)
    risk_warnings: list[str] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)


def _object_field(payload: Any, field: str, default=None):
    if payload is None:
        return default
    if isinstance(payload, dict):
        return payload.get(field, default)
    return getattr(payload, field, default)


def _metric_score(metric: Any) -> tuple[float, float] | None:
    if metric is None:
        return None
    score = _object_field(metric, "score")
    confidence = _object_field(metric, "confidence", 1.0)
    try:
        return float(score), float(confidence)
    except (TypeError, ValueError):
        return None


def _modality_metric(sentiment_output: Any, modality: str) -> tuple[float, float] | None:
    """Read a modality from either the X-MAF factor or the legacy shape."""

    modalities = _object_field(sentiment_output, "modalities", {}) or {}
    metric = _object_field(modalities, modality)
    if metric is not None:
        return _metric_score(metric)
    return _metric_score(_object_field(sentiment_output, f"{modality}_sentiment"))


def _deception_risk(sentiment_output: Any) -> str:
    deception = _object_field(sentiment_output, "deception")
    if deception is not None:
        return str(_object_field(deception, "risk_level", "LOW") or "LOW").upper()
    return str(
        _object_field(sentiment_output, "executive_deception_risk", "LOW") or "LOW"
    ).upper()


def _bounded_score(value: float) -> float:
    return min(100.0, max(0.0, value))


def _normalize_confidence(confidence: str | None) -> str:
    text = str(confidence or "medium").strip().lower()
    return text if text in CONFIDENCE_ORDER else "medium"


def _adjust_confidence(base_confidence: str | None, delta: int) -> str:
    normalized = _normalize_confidence(base_confidence)
    index = CONFIDENCE_ORDER.index(normalized)
    adjusted = min(len(CONFIDENCE_ORDER) - 1, max(0, index + delta))
    return CONFIDENCE_ORDER[adjusted]


def normalize_investment_horizon(horizon: str | None) -> str:
    text = str(horizon or "short_term").strip().lower().replace("_", " ")
    compact = text.replace(" ", "")
    return HORIZON_ALIASES.get(text, HORIZON_ALIASES.get(compact, "short_term"))


def aggregate_sentiment_score(sentiment_output: Any | None) -> float | None:
    """Return X-MAF's fused score, with a legacy segmented-output fallback."""

    if sentiment_output is None:
        return None
    composite_score = _object_field(sentiment_output, "composite_score")
    if composite_score is not None:
        try:
            return max(-1.0, min(1.0, float(composite_score)))
        except (TypeError, ValueError):
            return None
    weighted_parts: list[tuple[float, float]] = []
    for field, weight in (("news_sentiment", 0.50), ("social_sentiment", 0.20), ("transcript_sentiment", 0.30)):
        parsed = _metric_score(_object_field(sentiment_output, field))
        if parsed is None:
            continue
        score, confidence = parsed
        weighted_parts.append((score * confidence * weight, confidence * weight))
    denominator = sum(weight for _score, weight in weighted_parts)
    if denominator <= 0:
        return None
    return sum(score for score, _weight in weighted_parts) / denominator


def _sentiment_modifiers(sentiment_output: Any | None) -> tuple[float, int, float | None, list[str], list[str]]:
    score_adjustment = 0.0
    confidence_delta = 0
    modifiers: list[str] = []
    warnings: list[str] = []
    aggregate = aggregate_sentiment_score(sentiment_output)

    if aggregate is None:
        return score_adjustment, confidence_delta, None, modifiers, warnings

    if aggregate >= 0.35:
        score_adjustment += 3.0
        confidence_delta += 1
        modifiers.append(f"Positive aggregate sentiment ({aggregate:+.2f}) supports conviction.")
    elif aggregate <= -0.35:
        score_adjustment -= 5.0
        confidence_delta -= 1
        warnings.append(f"Negative aggregate sentiment ({aggregate:+.2f}) reduces conviction.")
    else:
        modifiers.append(f"Aggregate sentiment is neutral to modest ({aggregate:+.2f}).")

    transcript = _modality_metric(sentiment_output, "transcript")
    if transcript is not None and transcript[0] <= -0.25:
        score_adjustment -= 4.0
        confidence_delta -= 1
        warnings.append(f"Transcript sentiment is negative ({transcript[0]:+.2f}).")

    deception = _deception_risk(sentiment_output)
    if deception == "HIGH":
        score_adjustment -= 8.0
        confidence_delta -= 1
        warnings.append("Executive deception risk is HIGH.")
    elif deception == "MEDIUM":
        score_adjustment -= 4.0
        warnings.append("Executive deception risk is MEDIUM.")

    return score_adjustment, confidence_delta, aggregate, modifiers, warnings


def _regime_context(regime_output: Any | None, investment_horizon: str) -> dict[str, str]:
    return {
        "investment_horizon": investment_horizon,
        "overall": str(_object_field(regime_output, "overall_regime", "UNKNOWN")),
        "equity_trend": str(_object_field(regime_output, "equity_trend_regime", "UNKNOWN")),
        "volatility": str(_object_field(regime_output, "volatility_regime", "UNKNOWN")),
        "rates": str(_object_field(regime_output, "rate_regime", "UNKNOWN")),
        "macro_growth": str(_object_field(regime_output, "macro_growth_regime", "UNKNOWN")),
    }


def _long_term_regime_modifiers(context: dict[str, str]) -> tuple[float, int, list[str], list[str]]:
    score_adjustment = 0.0
    confidence_delta = 0
    modifiers: list[str] = ["Long-term horizon: fundamentals carry more weight than short-lived market swings."]
    warnings: list[str] = []

    if context["overall"] == "RISK_ON":
        score_adjustment += 1.0
        modifiers.append("Risk-on market regime gives a small long-term support.")
    elif context["overall"] == "RISK_OFF":
        score_adjustment -= 3.0
        warnings.append("Risk-off market regime is a caution, but it is less decisive for a long-term plan.")

    if context["volatility"] == "HIGH_VOL":
        score_adjustment -= 1.0
        warnings.append("High volatility may create larger short-term swings, even for long-term investors.")
    elif context["volatility"] == "LOW_VOL" and context["equity_trend"] == "BULL":
        score_adjustment += 1.0
        modifiers.append("Bull trend with low volatility modestly supports long-term conviction.")

    if context["rates"] == "TIGHTENING":
        score_adjustment -= 2.0
        warnings.append("Tightening rates can pressure leveraged or long-duration equities.")
    elif context["rates"] == "EASING":
        score_adjustment += 1.0
        modifiers.append("Easing rates are a supportive macro backdrop.")

    if context["macro_growth"] == "CONTRACTION":
        score_adjustment -= 5.0
        confidence_delta -= 1
        warnings.append("Macro growth regime is contractionary.")
    elif context["macro_growth"] == "SLOWDOWN":
        score_adjustment -= 2.0
        warnings.append("Macro growth regime is slowing.")
    elif context["macro_growth"] in {"EXPANSION", "RECOVERY"}:
        score_adjustment += 1.0
        modifiers.append(f"Macro growth regime is {context['macro_growth'].lower()}.")

    return score_adjustment, confidence_delta, modifiers, warnings


def _short_term_regime_modifiers(context: dict[str, str]) -> tuple[float, int, list[str], list[str]]:
    score_adjustment = 0.0
    confidence_delta = 0
    modifiers: list[str] = []
    warnings: list[str] = []
    modifiers.append("Short-term horizon: market regime and volatility have a direct effect on conviction.")

    if context["overall"] == "RISK_ON":
        score_adjustment += 2.0
        confidence_delta += 1
        modifiers.append("Risk-on market regime supports positive short-term signals.")
    elif context["overall"] == "RISK_OFF":
        score_adjustment -= 6.0
        confidence_delta -= 1
        warnings.append("Risk-off market regime reduces conviction.")

    if context["volatility"] == "HIGH_VOL":
        score_adjustment -= 4.0
        confidence_delta -= 1
        warnings.append("High-volatility regime may increase drawdown risk.")
    elif context["volatility"] == "LOW_VOL" and context["equity_trend"] == "BULL":
        score_adjustment += 2.0
        modifiers.append("Bull trend with low volatility allows a modest confidence lift.")

    if context["rates"] == "TIGHTENING":
        score_adjustment -= 2.0
        warnings.append("Tightening rates can pressure leveraged or long-duration equities.")
    elif context["rates"] == "EASING":
        score_adjustment += 1.0
        modifiers.append("Easing rates are a supportive macro backdrop.")

    if context["macro_growth"] == "CONTRACTION":
        score_adjustment -= 5.0
        confidence_delta -= 1
        warnings.append("Macro growth regime is contractionary.")
    elif context["macro_growth"] == "SLOWDOWN":
        score_adjustment -= 2.0
        warnings.append("Macro growth regime is slowing.")
    elif context["macro_growth"] in {"EXPANSION", "RECOVERY"}:
        score_adjustment += 1.0
        modifiers.append(f"Macro growth regime is {context['macro_growth'].lower()}.")

    return score_adjustment, confidence_delta, modifiers, warnings


def _intraday_regime_modifiers(context: dict[str, str]) -> tuple[float, int, list[str], list[str]]:
    score_adjustment = 0.0
    confidence_delta = -1
    modifiers: list[str] = ["Intraday horizon: current market regime matters more than long-term fundamentals."]
    warnings: list[str] = [
        "Intraday decisions need real-time price action, liquidity, and entry/exit levels; this pipeline does not yet include those inputs."
    ]

    if context["overall"] == "RISK_ON":
        score_adjustment += 1.0
        modifiers.append("Risk-on market regime is mildly supportive for intraday bias.")
    elif context["overall"] == "RISK_OFF":
        score_adjustment -= 8.0
        confidence_delta -= 1
        warnings.append("Risk-off market regime is a major caution for intraday trades.")

    if context["volatility"] == "HIGH_VOL":
        score_adjustment -= 6.0
        confidence_delta -= 1
        warnings.append("High volatility can make intraday trades move sharply against the position.")
    elif context["volatility"] == "LOW_VOL" and context["equity_trend"] == "BULL":
        score_adjustment += 1.0
        modifiers.append("Low volatility in a bull trend is mildly supportive intraday.")

    if context["rates"] == "TIGHTENING":
        score_adjustment -= 1.0
        warnings.append("Tightening rates add background caution.")

    if context["macro_growth"] == "CONTRACTION":
        score_adjustment -= 2.0
        warnings.append("Macro growth regime is contractionary.")
    elif context["macro_growth"] == "SLOWDOWN":
        score_adjustment -= 1.0
        warnings.append("Macro growth regime is slowing.")

    return score_adjustment, confidence_delta, modifiers, warnings


def _regime_modifiers(
    regime_output: Any | None,
    investment_horizon: str,
) -> tuple[float, int, dict[str, str], list[str], list[str]]:
    context = _regime_context(regime_output, investment_horizon)
    if investment_horizon == "long_term":
        score_adjustment, confidence_delta, modifiers, warnings = _long_term_regime_modifiers(context)
    elif investment_horizon == "intraday":
        score_adjustment, confidence_delta, modifiers, warnings = _intraday_regime_modifiers(context)
    else:
        score_adjustment, confidence_delta, modifiers, warnings = _short_term_regime_modifiers(context)
    return score_adjustment, confidence_delta, context, modifiers, warnings


def _apply_label_policy(
    base_label: str,
    score_label: str,
    alpha_score: float,
    regime_context: dict[str, str],
) -> str:
    horizon = regime_context.get("investment_horizon", "short_term")
    if (
        horizon != "long_term"
        and base_label == "BUY"
        and alpha_score < BUY_LOWER_HALF_MAX
        and regime_context.get("overall") == "RISK_OFF"
    ):
        return "WATCHLIST"
    return score_label


def combine_signals(
    fundamental_output: Any,
    sentiment_output: Any | None,
    regime_output: Any | None,
    investment_horizon: str | None = None,
) -> CombinationDecision:
    """Combine one ticker's fundamental, sentiment, and regime signals."""

    normalized_horizon = normalize_investment_horizon(investment_horizon)
    ticker = str(_object_field(fundamental_output, "ticker", "UNKNOWN"))
    alpha_score = float(_object_field(fundamental_output, "alpha_score", 0.0) or 0.0)
    base_label = assign_label(alpha_score)
    base_confidence = str(_object_field(fundamental_output, "confidence", "medium") or "medium")
    modifiers = [f"Fundamental score {alpha_score:.1f}/100 sets the base label {base_label}."]
    warnings = list(_object_field(fundamental_output, "red_flags", []) or [])
    diagnostics: list[str] = []

    sentiment_adj, sentiment_conf_delta, sentiment_score, sentiment_modifiers, sentiment_warnings = _sentiment_modifiers(
        sentiment_output
    )
    regime_adj, regime_conf_delta, regime_context, regime_modifiers, regime_warnings = _regime_modifiers(
        regime_output,
        normalized_horizon,
    )

    combined_score = _bounded_score(alpha_score + sentiment_adj + regime_adj)
    score_label = assign_label(combined_score)
    final_label = _apply_label_policy(base_label, score_label, alpha_score, regime_context)
    adjusted_confidence = _adjust_confidence(base_confidence, sentiment_conf_delta + regime_conf_delta)

    if final_label == "WATCHLIST":
        diagnostics.append("combiner: marginal BUY demoted to WATCHLIST in risk-off regime")
        warnings.append("Marginal buy is held on watchlist because market regime is risk-off.")
    if not sentiment_modifiers and sentiment_score is None:
        diagnostics.append("combiner: sentiment unavailable")
    if regime_context["overall"] == "UNKNOWN":
        diagnostics.append("combiner: regime unavailable or unknown")

    return CombinationDecision(
        ticker=ticker,
        base_label=base_label,
        final_label=final_label,
        alpha_score=alpha_score,
        combined_score=combined_score,
        base_confidence=base_confidence,
        adjusted_confidence=adjusted_confidence,
        sentiment_score=sentiment_score,
        regime_overall=regime_context["overall"],
        regime_context=regime_context,
        investment_horizon=normalized_horizon,
        modifiers=[*modifiers, *sentiment_modifiers, *regime_modifiers],
        risk_warnings=[*warnings, *sentiment_warnings, *regime_warnings],
        diagnostics=diagnostics,
    )
