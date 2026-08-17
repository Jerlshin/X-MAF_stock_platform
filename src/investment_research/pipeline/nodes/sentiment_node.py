"""Graph node wrapping the sentiment engine's fused-factor entry point."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from investment_research.platform.records import field_of
from investment_research.pipeline.state import StockOrchestratorState
from investment_research.contracts.evidence import IngestedSignal
from investment_research.analysis.sentiment.engine import SentimentNode
from investment_research.contracts.sentiment import SentimentAlphaFactor
from investment_research.pipeline.nodes.node_base import copy_errors


_DEFAULT_PROCESSOR: SentimentNode | None = None


def _get_default_processor() -> SentimentNode:
    global _DEFAULT_PROCESSOR
    if _DEFAULT_PROCESSOR is None:
        _DEFAULT_PROCESSOR = SentimentNode()
    return _DEFAULT_PROCESSOR




def _coerce_signal(payload: Any) -> IngestedSignal:
    if isinstance(payload, IngestedSignal):
        return payload
    return IngestedSignal.model_validate(payload)


def sentiment_regime_context(regime_output: Any | None) -> dict[str, Any] | None:
    """Map the regime engine's labels onto the sentiment fusion weight regimes."""

    if regime_output is None:
        return None
    overall = str(field_of(regime_output, "overall_regime", "UNKNOWN")).upper()
    equity = str(field_of(regime_output, "equity_trend_regime", "UNKNOWN")).upper()
    volatility = str(field_of(regime_output, "volatility_regime", "UNKNOWN")).upper()
    macro = str(field_of(regime_output, "macro_growth_regime", "UNKNOWN")).upper()

    if overall == "RISK_OFF" and volatility == "HIGH_VOL":
        label = "HIGH_VOL_PANIC"
    elif macro == "RECOVERY":
        label = "RECOVERY"
    elif overall == "RISK_ON" and equity == "BULL":
        label = "STABLE_BULL"
    elif overall == "RISK_OFF" and equity == "BEAR":
        label = "STABLE_BEAR"
    else:
        label = "UNKNOWN"

    features = field_of(regime_output, "features_used", {}) or {}
    return {
        "label": label,
        "volatility": float(field_of(features, "index_volatility_3m", 0.0) or 0.0),
        "sahm_indicator": 0.0,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _extract_factor(result: Any) -> SentimentAlphaFactor:
    if isinstance(result, dict) and "sentiment_analysis_report" in result:
        result = result["sentiment_analysis_report"]
    return SentimentAlphaFactor.model_validate(result)


def sentiment_node(state: StockOrchestratorState) -> StockOrchestratorState:
    """Run sentiment analysis for tickers that have ingested signals."""

    corpus_by_ticker = state.get("text_corpus_stream", {})
    diagnostics = list(state.get("diagnostics", []))
    errors = copy_errors(state)
    if state.get("replay_mode") and "precomputed_sentiment_outputs" in state:
        outputs = dict(state.get("precomputed_sentiment_outputs", {}))
        diagnostics.append(
            f"sentiment_node: replayed {len(outputs)} precomputed outputs"
        )
        next_state: StockOrchestratorState = dict(state)
        next_state["sentiment_outputs"] = outputs
        next_state["diagnostics"] = diagnostics
        next_state["errors"] = errors
        return next_state

    outputs: dict[str, SentimentAlphaFactor] = {}
    processor = state.get("sentiment_processor") or _get_default_processor()
    lookback_days = int(state.get("sentiment_lookback_days", 7))
    market_regime = sentiment_regime_context(state.get("regime_output"))

    for ticker in state.get("tickers", []):
        raw_payloads = corpus_by_ticker.get(ticker, [])
        if not raw_payloads:
            continue
        try:
            signals = [_coerce_signal(payload) for payload in raw_payloads]
            result = processor(
                {
                    "ticker": ticker,
                    "lookback_days": lookback_days,
                    "text_corpus_stream": signals,
                    "market_regime": market_regime,
                    "allow_llm": bool(state.get("refresh_data", True)),
                }
            )
            outputs[ticker] = _extract_factor(result)
        except Exception as exc:
            errors.setdefault(ticker, []).append(f"sentiment_node: {exc}")

    diagnostics.append(
        f"sentiment_node: scored {len(outputs)}/{len(state.get('tickers', []))} tickers"
    )

    next_state: StockOrchestratorState = dict(state)
    next_state["sentiment_outputs"] = outputs
    next_state["diagnostics"] = diagnostics
    next_state["errors"] = errors
    return next_state
