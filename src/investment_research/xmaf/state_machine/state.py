"""
LangGraph shared state — the single TypedDict that every node reads from and
partially updates.

Design rules:
- ``total=False`` so every node can return a partial dict and LangGraph merges
  it safely without breaking nodes that do not write every key.
- Report keys hold ``dict`` (i.e. ``.model_dump(mode="json")`` output) rather
  than Pydantic objects so the state is trivially JSON-serializable for
  LangGraph checkpointing.
- The ``market_regime`` key is written by the Regime Node (currently stubbed).
  The Sentiment Node reads it and degrades to ``UNKNOWN`` if absent.
"""

from __future__ import annotations

from typing import Dict, List

from typing_extensions import TypedDict

from investment_research.xmaf.connectors.schemas import IngestedSignal


class RegimeState(TypedDict):
    """Written by the Regime Node.  All fields are required when present."""

    label: str
    """One of: STABLE_BULL | STABLE_BEAR | HIGH_VOL_PANIC | RECOVERY | UNKNOWN."""

    volatility: float
    """Realized volatility proxy (e.g. 21-day annualized std-dev or VIX proxy)."""

    sahm_indicator: float
    """Sahm Rule recession signal from macro_connectors (0.0 → no recession risk)."""

    updated_at: str
    """ISO-8601 UTC timestamp of when this regime reading was last written."""


class GraphState(TypedDict, total=False):
    """The global LangGraph state dict.

    Every node returns a *partial* update — only the keys it owns.  LangGraph
    merges partial updates via its default reducer (last-write wins per key).

    Key ownership:
    ┌──────────────────────────────┬────────────────────────────┐
    │ Key                          │ Written by                 │
    ├──────────────────────────────┼────────────────────────────┤
    │ ticker, lookback_days        │ caller / graph entry       │
    │ text_corpus_stream           │ UnifiedDataFeeder          │
    │ market_regime                │ Regime Node (stub)         │
    │ sentiment_analysis_report    │ SentimentNode              │
    │ technical_analysis_report    │ Technical Node (stub)      │
    │ fundamental_analysis_report  │ Fundamental Node (stub)    │
    │ arbitrated_decision          │ Arbitrator Node (stub)     │
    └──────────────────────────────┴────────────────────────────┘
    """

    ticker: str
    lookback_days: int

    text_corpus_stream: List[IngestedSignal]
    """Normalized signals from UnifiedDataFeeder — upstream of every analysis node."""

    market_regime: RegimeState
    """Current market-regime reading.  Absence defaults to UNKNOWN in consumers."""

    sentiment_analysis_report: Dict
    """SentimentAlphaFactor.model_dump(mode='json') — written by SentimentNode."""

    technical_analysis_report: Dict
    """Output of the Technical Node (stub — schema TBD)."""

    fundamental_analysis_report: Dict
    """Output of the Fundamental Node (stub — schema TBD)."""

    arbitrated_decision: Dict
    """Final directional decision from the Arbitrator Node (stub — schema TBD)."""
