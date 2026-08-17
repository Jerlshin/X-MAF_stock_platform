"""Reusable fixtures for the X-MAF ingestion and sentiment contracts."""

from __future__ import annotations

from datetime import datetime, timezone


def make_ingested_signal(
    *,
    ticker: str = "AAPL",
    source_name: str = "fixture_news",
    content_type: str = "news_short",
    title: str = "Demand improves",
    body: str = "Demand improved in the latest channel checks and management raised its outlook.",
) -> dict:
    return {
        "source_id": f"{source_name}-{ticker}-1",
        "source_name": source_name,
        "content_type": content_type,
        "tickers": [ticker],
        "published_at": datetime(2026, 7, 17, tzinfo=timezone.utc),
        "canonical_url": f"https://example.com/{ticker.lower()}",
        "title": title,
        "body": body,
        "salience": 0.8,
        "source_credibility": 0.8,
        "raw_engagement": {},
        "is_ticker_resolved": True,
        "is_english": True,
        "is_substantive": True,
        "author_is_low_trust": False,
        "contains_financial_keywords": True,
    }


def make_sentiment_factor(
    *,
    ticker: str = "AAPL",
    score: float = 0.4,
    conviction: float = 0.7,
    lookback_days: int = 7,
    regime_label: str = "UNKNOWN",
) -> dict:
    return {
        "ticker": ticker,
        "evaluated_at": datetime(2026, 7, 17, tzinfo=timezone.utc),
        "lookback_days": lookback_days,
        "composite_score": score,
        "conviction": conviction,
        "contradiction_index": 0.1,
        "modalities": {
            "news": {
                "score": score,
                "confidence": conviction,
                "precision": 0.8,
                "weight_applied": 0.5,
                "sample_size": 1,
            },
            "social": {
                "score": 0.0,
                "confidence": 0.0,
                "precision": 0.0,
                "weight_applied": 0.2,
                "sample_size": 0,
            },
            "transcript": {
                "score": 0.0,
                "confidence": 0.0,
                "precision": 0.0,
                "weight_applied": 0.3,
                "sample_size": 0,
            },
        },
        "deception": {
            "composite_score": 0.0,
            "risk_level": "LOW",
            "axes": {},
            "flagged_hedges": [],
        },
        "regime": {
            "label": regime_label,
            "weight_vector": {"news": 0.5, "social": 0.2, "transcript": 0.3},
            "hype_handling": "neutral",
        },
        "narrative": {
            "headline_claim": f"Constructive sentiment for {ticker}",
            "plain_english": "News was mildly constructive.",
            "drivers": [],
        },
        "schema_version": "1.0",
    }
