"""Ranked table rows for tabular output.

Formatting only. `assign_label` moved to `scoring/labels.py` because the label
vocabulary is scoring policy; this function is the presentation half that
remained, and it is retained because it is still exercised by the test suite.
"""

from __future__ import annotations

from typing import Dict, Iterable, List

from investment_research.contracts.fundamentals import FundamentalAgentOutput
from investment_research.scoring.labels import assign_label

def build_ranked_rows(outputs: Iterable[FundamentalAgentOutput]) -> Dict[str, List[dict]]:
    grouped: Dict[str, List[dict]] = {}
    for output in outputs:
        grouped.setdefault(output.market, []).append(
            {
                "ticker": output.ticker,
                "market": output.market,
                "alpha_score": output.alpha_score,
                "model_ensemble_rank": output.model_ensemble_rank,
                "model_confidence_bucket": output.model_confidence_bucket,
                "model_disagreement_flag": output.model_disagreement_flag,
                "model_ensemble_method": output.model_ensemble_method,
                "model_signal": output.model_signal(),
                "label": assign_label(output.alpha_score),
                "confidence": output.confidence,
                "evidence": output.evidence[:3],
                "red_flags": output.red_flags[:3],
                "eligibility_status": output.eligibility_status,
            }
        )
    for market, rows in grouped.items():
        grouped[market] = sorted(
            rows,
            key=lambda row: (
                row["model_ensemble_rank"] is not None,
                row["model_ensemble_rank"] if row["model_ensemble_rank"] is not None else row["alpha_score"],
            ),
            reverse=True,
        )
    return grouped


__all__ = ["build_ranked_rows"]
