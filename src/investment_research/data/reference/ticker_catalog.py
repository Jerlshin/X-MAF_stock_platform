"""The selectable ticker universe, with the metadata a chooser needs.

This answers "what may a caller ask for, and how should it be labelled" — the
question the HTTP catalog route and the UI dropdown ask. It is reference data:
a universe, a display name, a sector, and index memberships.

It lived in `orchestration/live_runner.py`, which meant the HTTP layer had to
import the pipeline composition root — and therefore the entire graph, the
scoring engine, and every provider client — to render a dropdown.

Reads are cheap and local: the prepared model panels and the point-in-time
membership store are parquet files on disk. No database, no network. When
neither file is present the caller still gets the default universe rather than
an empty list, because an empty chooser is indistinguishable from an outage.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

from investment_research.contracts.market import (
    normalize_market,
    normalize_ticker_for_market,
)
from investment_research.data.reference.company_names import COMPANY_NAME_OVERRIDES
from investment_research.data.reference.ticker_maintenance import (
    normalize_us_ticker_universe,
)
from investment_research.data.reference.universes import (
    DEFAULT_INDIA_TICKERS,
    DEFAULT_US_TICKERS,
    INDIA_NIFTY_50_TICKERS,
    INDIA_NIFTY_BANK_TICKERS,
    INDIA_NIFTY_IT_TICKERS,
    US_DOW_30_TICKERS,
    US_NASDAQ_100_TICKERS,
)
from investment_research.platform.paths import INDIA_DATASETS_ROOT
from investment_research.platform.settings.runtime import (
    DEFAULT_INDIA_MODEL_FEATURE_PANEL,
    DEFAULT_US_MODEL_FEATURE_PANEL,
)


def _clean_text(value: Any) -> str:
    if value is None or pd.isna(value):
        return ""
    return str(value).strip()


def _load_project_us_tickers() -> list[str]:
    # Deferred: the full US universe is still declared inside the dataset
    # builder, which pulls in the training stack. Falling back to the reference
    # default keeps the catalog usable without it.
    try:
        from investment_research.data.fundamental.datasetBuilder import US_TICKERS
    except Exception:
        return list(DEFAULT_US_TICKERS)
    update = normalize_us_ticker_universe(list(US_TICKERS))
    return update.normalized_tickers or list(DEFAULT_US_TICKERS)


@lru_cache(maxsize=1)
def _latest_us_sector_by_ticker() -> dict[str, str]:
    """Return sectors from the latest prepared US model rebalance."""

    panel_path = Path(DEFAULT_US_MODEL_FEATURE_PANEL)
    if not panel_path.exists():
        return {}
    try:
        frame = pd.read_parquet(panel_path, columns=["rebalance_date", "ticker", "sector"])
    except Exception:
        return {}
    if frame.empty or "ticker" not in frame.columns:
        return {}
    if "rebalance_date" in frame.columns:
        frame = frame.copy()
        frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"], errors="coerce")
        latest = frame["rebalance_date"].max()
        if pd.notna(latest):
            frame = frame[frame["rebalance_date"].eq(latest)]
    return {
        _clean_text(record.get("ticker")).upper(): _clean_text(record.get("sector"))
        for record in frame.drop_duplicates(subset=["ticker"], keep="last").to_dict(orient="records")
        if _clean_text(record.get("ticker"))
    }


def reference_indices(symbol: str, market: str) -> list[str]:
    """Return the index memberships used to label and filter a symbol."""

    if market == "INDIA":
        indices = ["India Liquid Top 500"]
        if symbol in INDIA_NIFTY_50_TICKERS:
            indices.append("NIFTY 50")
        if symbol in INDIA_NIFTY_BANK_TICKERS:
            indices.append("NIFTY Bank")
        if symbol in INDIA_NIFTY_IT_TICKERS:
            indices.append("NIFTY IT")
        return indices

    indices = ["S&P 500"]
    if symbol in US_NASDAQ_100_TICKERS:
        indices.append("Nasdaq 100")
    if symbol in US_DOW_30_TICKERS:
        indices.append("Dow Jones 30")
    return indices


def available_us_tickers() -> list[dict[str, Any]]:
    """Return the project US ticker universe and UI filter metadata."""

    sectors = _latest_us_sector_by_ticker()
    return [
        {
            "symbol": ticker,
            "name": COMPANY_NAME_OVERRIDES.get(ticker, ticker),
            "sector": sectors.get(ticker, ""),
            "indices": reference_indices(ticker, "US"),
            "label": f"{ticker} - {COMPANY_NAME_OVERRIDES.get(ticker, ticker)}",
        }
        for ticker in _load_project_us_tickers()
    ]


def _india_rows_from_frame(frame: pd.DataFrame) -> list[dict[str, Any]]:
    if "ticker" not in frame.columns:
        return []

    rows: list[dict[str, Any]] = []
    deduped = frame.dropna(subset=["ticker"]).drop_duplicates(subset=["ticker"]).sort_values("ticker")
    for record in deduped.to_dict(orient="records"):
        symbol = normalize_ticker_for_market(_clean_text(record.get("ticker")), "INDIA")
        if not symbol:
            continue
        company_name = _clean_text(record.get("company_name")) or symbol
        sector = _clean_text(record.get("sector"))
        label = f"{symbol} - {company_name}" if company_name != symbol else symbol
        if sector:
            label = f"{label} ({sector})"
        rows.append(
            {
                "symbol": symbol,
                "name": company_name,
                "sector": sector,
                "indices": reference_indices(symbol, "INDIA"),
                "label": label,
            }
        )
    return rows


def _latest_india_panel_tickers() -> list[dict[str, Any]]:
    panel_path = Path(DEFAULT_INDIA_MODEL_FEATURE_PANEL)
    if not panel_path.exists():
        return []
    columns = ["rebalance_date", "ticker", "company_name", "sector"]
    try:
        frame = pd.read_parquet(panel_path, columns=columns)
    except Exception:
        frame = pd.read_parquet(panel_path)
    if "rebalance_date" in frame.columns and not frame.empty:
        frame = frame.copy()
        frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"], errors="coerce")
        latest = frame["rebalance_date"].max()
        if pd.notna(latest):
            frame = frame[frame["rebalance_date"].eq(latest)]
    return _india_rows_from_frame(frame)


def _membership_india_tickers() -> list[dict[str, Any]]:
    membership_path = INDIA_DATASETS_ROOT / "bhavcopy_stores" / "pit_membership.parquet"
    if not membership_path.exists():
        return []
    columns = ["symbol", "company_name", "sector", "effective_to"]
    try:
        frame = pd.read_parquet(membership_path, columns=columns)
    except Exception:
        frame = pd.read_parquet(membership_path)
    if "symbol" in frame.columns and "ticker" not in frame.columns:
        frame = frame.rename(columns={"symbol": "ticker"})
    if "effective_to" in frame.columns and not frame.empty:
        frame = frame.copy()
        frame["effective_to"] = pd.to_datetime(frame["effective_to"], errors="coerce")
        latest = frame["effective_to"].max()
        if pd.notna(latest):
            frame = frame[frame["effective_to"].eq(latest)]
    return _india_rows_from_frame(frame)


def available_india_tickers() -> list[dict[str, Any]]:
    """Return India tickers known to the prepared bhavcopy LambdaMART panel."""

    rows = _latest_india_panel_tickers() or _membership_india_tickers()
    if rows:
        return rows
    return [
        {
            "symbol": ticker,
            "name": ticker,
            "sector": "",
            "indices": reference_indices(ticker, "INDIA"),
            "label": ticker,
        }
        for ticker in DEFAULT_INDIA_TICKERS
    ]


def available_market_tickers(market: str | None = "US") -> list[dict[str, Any]]:
    """Return UI ticker choices for the selected market."""

    normalized_market = normalize_market(market)
    if normalized_market == "INDIA":
        return available_india_tickers()
    return available_us_tickers()
