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
    precomputed_fundamental_outputs: List[FundamentalAgentOutput]
    model_feature_frame: Any
    sentiment_lookback_days: int
    text_corpus_stream: Dict[str, List[Any]]
    ingestion_feeder: Any
    ingestion_status: Dict[str, Any]
    ownership_overlays: Dict[str, Any]
    ownership_status: Dict[str, str]
    sentiment_outputs: Dict[str, Any]
    precomputed_sentiment_outputs: Dict[str, Any]
    sentiment_processor: Any
    regime_features: Any
    regime_price_frame: Any
    regime_vix_frame: Any
    regime_macro_frame: Any
    price_frames: Dict[str, Any]
    benchmark_price_frame: Any
    company_profiles: Dict[str, Dict[str, Any]]
    fetch_live_regime_features: bool
    regime_engine: Any
    regime_output: Any
    precomputed_regime_output: Any
    combiner_engine: Any
    combiner_explanation_client: Any
    combiner_ollama_model: str
    enable_combiner_llm_explanations: bool
    recommendation_evidence_context: Dict[str, Any]
    component_hashes: Dict[str, Dict[str, str]]
    evidence_digests: Dict[str, str]
    replay_published_labels: Dict[str, str]
    replay_label_policy_reasons: Dict[str, str]
    replay_explanations: Dict[str, Dict[str, Any]]
    replay_mode: bool
    refresh_data: bool
    manifest_digest: str
    expected_scoring_digest: str
    enable_label_stability: bool
    label_policy_store: Any
    material_events: Dict[str, str]
    combined_recommendations: List[Any]
    fundamental_outputs: List[FundamentalAgentOutput]
    news_store: Any
    news_digest: Dict[str, Any]
    diagnostics: List[str]
    errors: Dict[str, List[str]]
    run_metrics: Dict[str, Any]
    report_markdown: Optional[str]
    report_audience: str
    enable_capital_returns: bool
    enable_valuation: bool
    enable_phase8_analysis: bool
    report_path: Optional[str]
    report_pdf_path: Optional[str]
