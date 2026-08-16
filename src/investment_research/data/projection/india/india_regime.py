"""Read normalized India regime inputs from the point-in-time store."""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from investment_research.data.acquisition.us.market_data import RegimeMarketData
from investment_research.data.store.repositories.market import MarketRepository


INDEX_ALIASES = {
    "benchmark": ("NIFTY 50", "NIFTY50", "NIFTY"),
    "volatility": ("INDIA VIX", "INDIAVIX"),
}
MACRO_COLUMNS = {
    "RBI_POLICY_REPO_RATE": "repo_rate",
    "INDIA_GSEC_2Y_YIELD": "india_2y_yield",
    "INDIA_GSEC_10Y_YIELD": "india_10y_yield",
}


def _naive_index(values) -> pd.DatetimeIndex:
    index = pd.DatetimeIndex(pd.to_datetime(list(values)))
    return index.tz_localize(None) if index.tz is not None else index


def _bar_frame(rows) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Open": [row.open for row in rows],
            "High": [row.high for row in rows],
            "Low": [row.low for row in rows],
            "Close": [row.close for row in rows],
            "Volume": [row.volume for row in rows],
        },
        index=_naive_index(row.session_date for row in rows),
    ).sort_index().dropna(subset=["Close"])


def _legacy_level_frame(rows) -> pd.DataFrame:
    return pd.DataFrame(
        {"Close": [row.value for row in rows]},
        index=_naive_index(row.observed_at for row in rows),
    ).sort_index().dropna(subset=["Close"])


def _macro_frame(rows) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame()
    source = pd.DataFrame({
        "date": _naive_index(row.observed_at for row in rows),
        "series_code": [row.series_code for row in rows],
        "value": [row.value for row in rows],
    })
    frame = source.pivot_table(index="date", columns="series_code", values="value", aggfunc="last")
    frame = frame.rename(columns=MACRO_COLUMNS).sort_index()
    selected = [column for column in MACRO_COLUMNS.values() if column in frame.columns]
    frame = frame[selected].apply(pd.to_numeric, errors="coerce").ffill().dropna(how="all")
    if frame.empty:
        return frame

    repo = frame.get("repo_rate", pd.Series(dtype=float)).dropna().sort_index()
    changes: list[float] = []
    for index_value in frame.index:
        latest = repo[repo.index <= index_value]
        prior = repo[repo.index <= index_value - pd.DateOffset(months=6)]
        changes.append(float(latest.iloc[-1] - prior.iloc[-1]) if not latest.empty and not prior.empty else np.nan)
    frame["rate_change_6m"] = changes
    if {"india_10y_yield", "india_2y_yield"}.issubset(frame.columns):
        frame["yield_curve_slope"] = frame["india_10y_yield"] - frame["india_2y_yield"]
    else:
        frame["yield_curve_slope"] = np.nan
    return frame


class IndiaRegimeAdapter:
    """Build the exact frames consumed by the regime classifier without I/O."""

    def __init__(self, repository: MarketRepository | None = None) -> None:
        self.repository = repository or MarketRepository()

    def _index_frame(
        self,
        aliases: tuple[str, ...],
        *,
        start: datetime,
        known_by: datetime,
    ) -> tuple[pd.DataFrame, str]:
        # The canonical official NSE bar is always attempted first.
        bars = self.repository.daily_index_bars(aliases[0], start, known_by, known_by=known_by)
        if bars:
            return _bar_frame(bars), "loaded:nse_indices"
        # Read-only compatibility for stores created before index_bars existed.
        for code in aliases:
            levels = self.repository.index_history(code, start, known_by, known_by=known_by)
            if levels:
                return _legacy_level_frame(levels), "loaded:india_store_legacy_levels"
        return pd.DataFrame(), "missing:india_store"

    def load(
        self,
        *,
        known_by: datetime,
        lookback_days: int = 370,
        include_macro: bool = True,
        macro_lookback_days: int = 550,
    ) -> RegimeMarketData | None:
        start = known_by - timedelta(days=lookback_days)
        price_frame, benchmark_status = self._index_frame(
            INDEX_ALIASES["benchmark"], start=start, known_by=known_by,
        )
        vix_frame, volatility_status = self._index_frame(
            INDEX_ALIASES["volatility"], start=start, known_by=known_by,
        )
        if price_frame.empty or vix_frame.empty:
            return None

        macro = None
        macro_status = "disabled:caller"
        if include_macro:
            rows = self.repository.macro_series(
                MACRO_COLUMNS,
                known_by - timedelta(days=macro_lookback_days),
                known_by,
                known_by=known_by,
            )
            prepared = _macro_frame(rows)
            macro = prepared if not prepared.empty else None
            if macro is None:
                macro_status = "missing:rbi_dbie"
            elif {"repo_rate", "india_2y_yield", "india_10y_yield"}.issubset(macro.columns):
                macro_status = "loaded:rbi_dbie"
            else:
                macro_status = "partial:rbi_dbie"

        return RegimeMarketData(
            price_frame=price_frame,
            vix_frame=vix_frame,
            macro_frame=macro,
            source_status={
                "benchmark": benchmark_status,
                "volatility": volatility_status,
                "macro": macro_status,
            },
            fetched_at=known_by.isoformat(),
        )


__all__ = ["IndiaRegimeAdapter"]
