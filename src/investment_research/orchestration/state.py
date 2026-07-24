"""Shared state contract for the stock research orchestrator."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, TypedDict

from investment_research.data.fundamental.schemas import FundamentalAgentOutput, FundamentalSnapshot


class StockOrchestratorState(TypedDict, total=False):
    """State passed between orchestrator graph nodes."""

    run_id: str
    as_of_date: str
    horizon: str
    market: str
    tickers: List[str]
    fundamental_snapshots: List[FundamentalSnapshot]
    fundamental_peer_snapshots: List[FundamentalSnapshot]
    model_feature_frame: Any
    sentiment_lookback_days: int
    text_corpus_stream: Dict[str, List[Any]]
    ingestion_feeder: Any
    ingestion_status: Dict[str, Any]
    ownership_overlays: Dict[str, Any]
    ownership_status: Dict[str, str]
    sentiment_outputs: Dict[str, Any]
    sentiment_processor: Any
    regime_features: Any
    regime_price_frame: Any
    regime_vix_frame: Any
    regime_macro_frame: Any
    fetch_live_regime_features: bool
    regime_engine: Any
    regime_output: Any
    combiner_engine: Any
    combiner_explanation_client: Any
    combiner_ollama_model: str
    enable_combiner_llm_explanations: bool
    recommendation_evidence_context: Dict[str, Any]
    combined_recommendations: List[Any]
    fundamental_outputs: List[FundamentalAgentOutput]
    diagnostics: List[str]
    errors: Dict[str, List[str]]
    report_markdown: Optional[str]
