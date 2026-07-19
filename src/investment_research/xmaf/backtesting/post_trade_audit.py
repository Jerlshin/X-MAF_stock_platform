"""
Post-trade audit — Step 15 (backtesting integration).

Compares the ``SentimentAlphaFactor`` prediction against the observed trade
return, and emits a structured audit record for calibration and attribution.

Schema keys consumed
--------------------
``ticker``              — equity symbol
``evaluated_at``        — ISO-8601 timestamp of the prediction
``composite_score``     — directional prediction, range [-1, 1]
``conviction``          — confidence, range [0, 1]
``contradiction_index`` — disagreement penalty, range [0, 1]
``modalities``          — per-modality factor breakdown
``deception``           — deception block (risk_level, composite_score)
``regime``              — regime context at prediction time
``schema_version``      — for forward-compat tracking
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def audit_sentiment_prediction(
    sentiment_report: Optional[Dict[str, Any]],
    actual_return: float,
    trade_date: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Compare a sentiment prediction against the observed post-trade return.

    Parameters
    ----------
    sentiment_report:
        ``SentimentAlphaFactor.model_dump(mode='json')`` for the trade.
        Accepts ``None`` — returns an error record gracefully.
    actual_return:
        Realised return over the lookback window (decimal, e.g. 0.03 = +3 %).
    trade_date:
        Optional date of trade execution for cross-referencing market data.

    Returns
    -------
    Dict[str, Any]
        Structured audit record ready for the post-trade log.
    """
    if not sentiment_report:
        return {
            "error": "empty sentiment report",
            "actual_return": actual_return,
            "trade_date": trade_date.isoformat() if trade_date else None,
        }

    try:
        score          = float(sentiment_report.get("composite_score",    0.0))
        conviction     = float(sentiment_report.get("conviction",         0.0))
        contradiction  = float(sentiment_report.get("contradiction_index", 0.0))
        ticker         = str(sentiment_report.get("ticker",         "UNKNOWN"))
        evaluated_at   = str(sentiment_report.get("evaluated_at",   ""))
        schema_version = str(sentiment_report.get("schema_version", "1.0"))

        deception  = sentiment_report.get("deception", {}) or {}
        ds         = float(deception.get("composite_score", 0.0))
        risk_level = str(deception.get("risk_level", "LOW"))

        regime       = sentiment_report.get("regime", {}) or {}
        regime_label = str(regime.get("label", "UNKNOWN"))

        modalities = sentiment_report.get("modalities", {}) or {}
    except (TypeError, ValueError, AttributeError) as exc:
        logger.warning("post_trade_audit: parse failure (%s)", exc)
        return {
            "error": str(exc),
            "actual_return": actual_return,
            "trade_date": trade_date.isoformat() if trade_date else None,
        }

    correct_direction = (score > 0 and actual_return > 0) or (score < 0 and actual_return < 0)
    prediction_error  = abs(score) - abs(actual_return)

    modality_audit: List[Dict[str, Any]] = []
    for m_name, m_data in modalities.items():
        if not isinstance(m_data, dict):
            continue
        modality_audit.append({
            "modality":    m_name,
            "score":       m_data.get("score",          0.0),
            "confidence":  m_data.get("confidence",     0.0),
            "precision":   m_data.get("precision",      0.0),
            "weight":      m_data.get("weight_applied", 0.0),
            "sample_size": m_data.get("sample_size",    0),
        })

    record = {
        "ticker":              ticker,
        "evaluated_at":        evaluated_at,
        "trade_date":          trade_date.isoformat() if trade_date else None,
        "predicted_score":     score,
        "conviction":          conviction,
        "contradiction_index": contradiction,
        "actual_return":       actual_return,
        "correct_direction":   correct_direction,
        "prediction_error":    prediction_error,
        "regime_label":        regime_label,
        "deception_ds":        ds,
        "deception_risk":      risk_level,
        "modality_breakdown":  modality_audit,
        "schema_version":      schema_version,
    }

    logger.info(
        "Audit: %s predicted=%.3f actual=%.3f correct=%s DS=%.2f",
        ticker, score, actual_return, correct_direction, ds,
    )
    return record


def batch_audit(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate audit records into a summary with directional accuracy.

    Parameters
    ----------
    records:
        List of outputs from :func:`audit_sentiment_prediction`.

    Returns
    -------
    Dict[str, Any]
        Total count, correct count, accuracy, mean absolute prediction error.
    """
    if not records:
        return {"total": 0, "correct": 0, "accuracy": 0.0, "mean_prediction_error": 0.0}

    valid      = [r for r in records if "error" not in r]
    if not valid:
        return {"total": len(records), "correct": 0, "accuracy": 0.0, "mean_prediction_error": 0.0}

    correct    = sum(1 for r in valid if r.get("correct_direction"))
    errors     = [abs(r.get("prediction_error", 0.0)) for r in valid]
    mean_error = sum(errors) / len(errors) if errors else 0.0

    return {
        "total":                 len(records),
        "valid":                 len(valid),
        "correct":               correct,
        "accuracy":              correct / len(valid),
        "mean_prediction_error": mean_error,
    }
