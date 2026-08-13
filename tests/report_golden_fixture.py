"""Sanitized deterministic fixture for long-term report/replay contracts."""

from __future__ import annotations

from investment_research.data.fundamental.schemas import (
    FundamentalAgentOutput,
    FundamentalSnapshot,
)
from investment_research.orchestration.graph import build_graph
from investment_research.orchestration.regime.schemas import RegimeNodeOutput


AS_OF_DATE = "2026-08-12"
SCORED_TICKERS = ("CESC.NS", "HDFCBANK.NS", "TCS.NS")
UNSCORED_TICKER = "MISSING.NS"


def _series(base: float) -> dict[str, float]:
    return {
        "2024-03-31": base,
        "2025-03-31": base * 1.08,
        "2026-03-31": base * 1.16,
    }


def _snapshot(
    ticker: str,
    *,
    sector: str,
    industry: str,
    eligible: bool = True,
) -> FundamentalSnapshot:
    return FundamentalSnapshot(
        ticker=ticker,
        market="INDIA",
        currency="INR",
        sector=sector,
        industry=industry,
        as_of_date=AS_OF_DATE,
        fiscal_period_end="2026-03-31",
        raw_statements={},
        derived_metrics={
            "annual_revenue": _series(100_000_000_000.0),
            "annual_operating_income": _series(15_000_000_000.0),
            "annual_net_income": _series(10_000_000_000.0),
            "annual_free_cash_flow": _series(8_000_000_000.0),
            "annual_total_assets": _series(120_000_000_000.0),
            "annual_total_liabilities": _series(45_000_000_000.0),
            "annual_equity": _series(75_000_000_000.0),
            "annual_total_debt": _series(12_000_000_000.0),
            "annual_cash": _series(5_000_000_000.0),
        },
        missing_fields=[] if eligible else ["latest_revenue", "latest_equity"],
        eligibility_status="ELIGIBLE" if eligible else "INCOMPLETE",
        eligibility_reasons=[] if eligible else ["Published financials are incomplete."],
        source_freshness={"annual_statement_age_days": 134},
        data_quality_score=92.0 if eligible else 35.0,
        effective_statement_age_days=134,
        effective_period_end="2026-03-31",
        statement_basis="audited_annual",
        field_provenance={
            "annual_revenue": {
                "source": "sanitized_fixture",
                "period_end": "2026-03-31",
            }
        },
    )


def _output(
    ticker: str,
    *,
    sector: str,
    score: float,
    peer_type: str,
    peer_count: int,
) -> FundamentalAgentOutput:
    financial = "bank" in sector.lower() or "financial" in sector.lower()
    peer_quality = (
        "market_fallback"
        if peer_type == "market"
        else "sector_robust" if peer_count >= 15 else "sector_thin"
    )
    metrics = {
        "roe": 0.18 if financial else 0.14,
        "operating_margin": 0.21,
        "debt_to_equity": 0.72 if financial else 0.28,
        "revenue_cagr_3y": 0.08,
        "piotroski_f_score": 7.0,
    }
    return FundamentalAgentOutput(
        ticker=ticker,
        market="INDIA",
        currency="INR",
        as_of_date=AS_OF_DATE,
        fiscal_period_end="2026-03-31",
        eligibility_status="ELIGIBLE",
        data_quality_score=92.0,
        timestamp="2026-08-12T12:00:00Z",
        alpha_score=score,
        raw_quality_score=7.4,
        raw_growth_score=6.2,
        raw_safety_score=6.8,
        raw_valuation_score=5.5,
        top_drivers=[("Return on equity", 7.4), ("Revenue CAGR (3Y)", 6.2)],
        red_flags=["Negative 3-year revenue CAGR"] if ticker == "CESC.NS" else [],
        key_metrics=metrics,
        confidence="medium",
        peer_group_type=peer_type,
        peer_group_label=sector if peer_type == "sector" else "INDIA",
        peer_count=peer_count,
        peer_quality=peer_quality,
        suppressed_dimensions=(
            {"valuation": "Valuation ranking requires at least 15 same-sector peers."}
            if peer_quality != "sector_robust"
            else {}
        ),
        annual_statement_age_days=134,
        effective_statement_age_days=134,
        effective_period_end="2026-03-31",
        statement_basis="audited_annual",
        evidence=[
            {
                "metric": "Return on equity",
                "value": metrics["roe"],
                "peer_median": 0.12,
                "impact": "positive",
                "note": "Sanitized peer comparison.",
            },
            {
                "metric": "Debt to equity",
                "value": metrics["debt_to_equity"],
                "peer_median": 0.50,
                "impact": "negative" if financial else "positive",
                "note": "Sanitized peer comparison.",
            },
        ],
    )


def _regime() -> RegimeNodeOutput:
    return RegimeNodeOutput(
        equity_trend_regime="SIDEWAYS",
        volatility_regime="NORMAL_VOL",
        rate_regime="NEUTRAL",
        macro_growth_regime="EXPANSION",
        overall_regime="MIXED",
        subregime_coverage=0.75,
        drivers=["Sanitized India market fixture."],
        features_used={},
        diagnostics=[],
    )


def completed_golden_state() -> dict:
    """Return a completed, network-free state with scored and unscored cases."""

    snapshots = [
        _snapshot("CESC.NS", sector="Utilities", industry="Electric Utilities"),
        _snapshot("HDFCBANK.NS", sector="Financial Services", industry="Banks"),
        _snapshot("TCS.NS", sector="Information Technology", industry="IT Services"),
        _snapshot(
            UNSCORED_TICKER,
            sector="Sector not classified",
            industry="Industry not classified",
            eligible=False,
        ),
    ]
    outputs = [
        _output(
            "CESC.NS",
            sector="Utilities",
            score=42.0,
            peer_type="market",
            peer_count=10,
        ),
        _output(
            "HDFCBANK.NS",
            sector="Financial Services",
            score=58.0,
            peer_type="sector",
            peer_count=8,
        ),
        _output(
            "TCS.NS",
            sector="Information Technology",
            score=68.0,
            peer_type="sector",
            peer_count=15,
        ),
    ]
    return build_graph().invoke(
        {
            "run_id": "sanitized-india-long-term",
            "as_of_date": AS_OF_DATE,
            "horizon": "long_term",
            "market": "INDIA",
            "tickers": [*SCORED_TICKERS, UNSCORED_TICKER],
            "fundamental_snapshots": snapshots,
            "fundamental_peer_snapshots": [],
            "text_corpus_stream": {
                "CESC.NS": [],
                "HDFCBANK.NS": [],
                "TCS.NS": [],
                UNSCORED_TICKER: [],
            },
            "ownership_overlays": {},
            "sentiment_lookback_days": 7,
            "precomputed_fundamental_outputs": outputs,
            "precomputed_sentiment_outputs": {},
            "precomputed_regime_output": _regime(),
            "recommendation_evidence_context": {
                "model_available": False,
                "model_status": "sanitized_fixture",
            },
            "replay_mode": True,
            "enable_label_stability": False,
            "enable_combiner_llm_explanations": False,
            "diagnostics": [],
            "errors": {},
        }
    )


__all__ = [
    "AS_OF_DATE",
    "SCORED_TICKERS",
    "UNSCORED_TICKER",
    "completed_golden_state",
]
