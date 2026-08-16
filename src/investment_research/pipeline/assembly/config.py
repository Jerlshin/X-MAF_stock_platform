"""What a caller asked for, and what the run will actually do.

`run_live_pipeline()` takes 31 keyword arguments, and its internals threaded
most of them through eight call sites individually. Two things went wrong with
that. Values that had been normalised (`normalized_market`) travelled beside
values that had not (`market`), so every call site had to know which was which.
And derived facts — the resolved decision date, whether this run may refresh —
were recomputed or passed along by hand.

Two types instead:

`RunRequest` is the caller's intent, verbatim. Nothing is validated here,
because validation must happen exactly where it happened before: a replay never
looked at `tickers` or `market`, and constructing a request must not start
raising for inputs a replay legitimately ignores.

`ResolvedRun` is what the live path decided: a normalised market, a parsed
ticker list, a concrete decision date, and the single authoritative answer to
"may this run touch a provider". Producing it is the one place those checks
run.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable

from investment_research.contracts.market import normalize_market, parse_tickers
from investment_research.data.imports.store import DEFAULT_SCREENER_IMPORT_DB_PATH
from investment_research.platform.settings.runtime import (
    DEFAULT_DB_PATH,
    DEFAULT_OWNERSHIP_DB_PATH,
    DEFAULT_REPORT_DIR,
)


@dataclass(frozen=True)
class RunRequest:
    """The arguments to one pipeline run, exactly as the caller supplied them."""

    tickers: Iterable[str] | str
    market: str = "US"
    horizon: str = "long_term"
    as_of_date: str | None = None
    db_path: str | Path = DEFAULT_DB_PATH
    ownership_db_path: str | Path = DEFAULT_OWNERSHIP_DB_PATH
    screener_import_db_path: str | Path = DEFAULT_SCREENER_IMPORT_DB_PATH
    report_dir: str | Path = DEFAULT_REPORT_DIR
    refresh_data: bool = False
    allow_cache_fallback: bool = True
    include_macro: bool = True
    model_feature_panel: str | Path | None = None
    use_live_model_features: bool = True
    sentiment_lookback_days: int = 7
    enable_llm_explanations: bool = False
    ollama_model: str | None = None
    save_report: bool = True
    save_manifest_snapshot: bool = True
    manifest_path: str | Path | None = None
    replay_manifest: str | Path | None = None
    strict_replay: bool = True
    enable_label_stability: bool = True
    label_history_db_path: str | Path | None = None
    material_events: dict[str, str] | None = None
    report_audience: str = "retail"
    enable_capital_returns: bool = False
    enable_valuation: bool = False
    enable_phase8_analysis: bool = False
    india_coordinator: Any | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_manifest is not None

    def resolve(self) -> "ResolvedRun":
        """Normalise and validate the live-run inputs.

        Kept in the same order as the checks it replaces, so the error a caller
        sees for a bad argument is the error they saw before.
        """

        normalized_market = normalize_market(self.market)
        normalized_tickers = parse_tickers(self.tickers, market=normalized_market)
        if not normalized_tickers:
            raise ValueError("At least one ticker is required.")
        if not 1 <= self.sentiment_lookback_days <= 30:
            raise ValueError("sentiment_lookback_days must be between 1 and 30.")

        as_of_date = self.as_of_date or date.today().isoformat()
        # Current providers must never leak into a historical decision boundary,
        # even when a caller accidentally leaves refresh_data=True.
        runtime_refresh = bool(
            self.refresh_data and str(as_of_date)[:10] == date.today().isoformat()
        )
        return ResolvedRun(
            market=normalized_market,
            tickers=normalized_tickers,
            as_of_date=as_of_date,
            runtime_refresh=runtime_refresh,
        )


@dataclass(frozen=True)
class ResolvedRun:
    """The normalised, validated facts every assembly stage needs."""

    market: str
    tickers: list[str]
    as_of_date: str
    runtime_refresh: bool

    @property
    def is_india(self) -> bool:
        return self.market == "INDIA"
