"""Production entrypoint for the fundamental agent."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

import pandas as pd

from investment_research.analysis.fundamental.explanation_engine import build_outputs
from investment_research.analysis.fundamental.feature_builder import build_feature_rows
from investment_research.analysis.narration.fundamental import (
    LLMExplanationService,
    attach_llm_explanations,
)
from investment_research.analysis.fundamental.model_scorer import ENSEMBLE_OUTPUT_FIELDS, ModelScoringService
from investment_research.analysis.fundamental.score_engine import score_feature_rows
from investment_research.contracts.fundamentals import FundamentalAgentOutput, FundamentalSnapshot


def _merge_model_scores(
    scored_rows: List[Dict[str, Any]],
    model_scores: pd.DataFrame,
    id_col: str = "ticker",
) -> List[Dict[str, Any]]:
    scores_by_ticker = model_scores.set_index(id_col).to_dict(orient="index")
    for row in scored_rows:
        model_fields = scores_by_ticker.get(row["ticker"], {})
        for field in ENSEMBLE_OUTPUT_FIELDS:
            row[field] = model_fields.get(field)
    return scored_rows


def run_fundamental_agent(
    snapshots: Iterable[FundamentalSnapshot],
    model_feature_frame: pd.DataFrame | None = None,
    model_scorer: ModelScoringService | None = None,
    market: str | None = "US",
    llm_explanation_service: LLMExplanationService | None = None,
    llm_explanation_limit: int | None = None,
) -> List[FundamentalAgentOutput]:
    """
    Run deterministic fundamental scoring with optional LambdaMART ensemble scoring.

    `model_feature_frame` must already match the final LambdaMART feature schema.
    When it is omitted, this function preserves the original deterministic-only
    agent behavior.
    """
    features = build_feature_rows(snapshots)
    scored = score_feature_rows(features)
    if model_feature_frame is not None:
        scorer = model_scorer or ModelScoringService.for_market(market)
        model_scores = scorer.score_universe(model_feature_frame)
        scored = _merge_model_scores(scored, model_scores)
    outputs = build_outputs(scored)
    if llm_explanation_service is not None:
        outputs = attach_llm_explanations(
            outputs,
            explanation_service=llm_explanation_service,
            limit=llm_explanation_limit,
        )
    return outputs
