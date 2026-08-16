"""Request bodies for the HTTP API.

These are the wire contract, not internal types: field names appear in the
checked-in UI and in any client built against `/docs`. Renaming one is a
breaking change even when the pipeline argument behind it is unchanged.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ReportRequest(BaseModel):
    tickers: list[str] = Field(default_factory=list)
    market: str = "US"
    horizon: str = "long_term"
    refresh_data: bool = False
    include_macro: bool = True
    sentiment_lookback_days: int = Field(default=7, ge=1, le=30)
    enable_llm_explanations: bool = False
    model_feature_panel: str | None = None
    as_of_date: str | None = None
    replay_manifest: str | None = None
    enable_label_stability: bool = True
    report_audience: Literal["retail", "analyst"] = "retail"
    enable_capital_returns: bool = False
    enable_valuation: bool = False
    enable_phase8_analysis: bool = False
