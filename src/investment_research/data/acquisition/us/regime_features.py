"""Build the market-regime columns the trained model expects.

These eight columns describe the market a decision is made in — index trend,
volatility level, yield-curve shape, policy rate direction — and the model was
trained with them present, so live scoring has to produce them the same way.

This is network I/O: index and volatility history come from the price provider,
rates from FRED. That is why it lives in `data/acquisition/` rather than beside
the analysis that consumes it, and why every lookup is `as-of` rather than
latest — a regime feature for a 2020 decision date must be built from what was
observable in 2020.

Every download failure degrades to NaN rather than raising. A regime column
that cannot be built is unknown, and the model treats it as missing; making the
whole run fail because FRED was briefly unavailable would be worse.
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd
import yfinance as yf

from investment_research.data.reference.benchmarks import REGIME_FRED_SERIES

log = logging.getLogger(__name__)


def _download_close_prices(tickers: list[str], start: str, end: str) -> pd.DataFrame:
    """Download adjusted close prices and return an empty frame on failure."""
    try:
        raw = yf.download(tickers, start=start, end=end, auto_adjust=True, progress=False)
    except Exception as exc:
        log.warning("Regime yfinance download failed: %s", exc)
        return pd.DataFrame()

    if raw.empty:
        return pd.DataFrame()
    if isinstance(raw.columns, pd.MultiIndex):
        close = raw["Close"]
    else:
        close = raw[["Close"]].rename(columns={"Close": tickers[0]})
    close.index = pd.to_datetime(close.index)
    return close.sort_index()


def _download_fred_series(series_id: str, start: str, end: str) -> pd.Series:
    """Download a FRED series with pandas only; return empty series on failure."""
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    try:
        frame = pd.read_csv(url)
    except Exception as exc:
        log.warning("FRED download failed for %s: %s", series_id, exc)
        return pd.Series(dtype=float)

    if "observation_date" not in frame.columns or series_id not in frame.columns:
        log.warning("FRED response for %s did not contain expected columns.", series_id)
        return pd.Series(dtype=float)

    frame["observation_date"] = pd.to_datetime(frame["observation_date"], errors="coerce")
    values = pd.to_numeric(frame[series_id].replace(".", np.nan), errors="coerce")
    series = pd.Series(values.to_numpy(dtype=float), index=frame["observation_date"])
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    return series[(series.index >= start_ts) & (series.index <= end_ts)].dropna().sort_index()


def _latest_on_or_before(series: pd.Series, date: pd.Timestamp) -> float:
    values = series.dropna().sort_index()
    if values.empty:
        return np.nan
    values = values[values.index <= date]
    return float(values.iloc[-1]) if not values.empty else np.nan


def _return_over_observations(series: pd.Series, date: pd.Timestamp, observations: int) -> float:
    values = series.dropna().sort_index()
    if values.empty:
        return np.nan
    values = values[values.index <= date]
    if len(values) <= observations:
        return np.nan
    start_value = float(values.iloc[-observations - 1])
    end_value = float(values.iloc[-1])
    if start_value <= 0:
        return np.nan
    return (end_value / start_value) - 1.0


def _price_to_moving_average(series: pd.Series, date: pd.Timestamp, observations: int) -> float:
    values = series.dropna().sort_index()
    if values.empty:
        return np.nan
    values = values[values.index <= date]
    if len(values) < observations:
        return np.nan
    moving_average = float(values.tail(observations).mean())
    latest = float(values.iloc[-1])
    if moving_average <= 0:
        return np.nan
    return (latest / moving_average) - 1.0


def _change_since_date(series: pd.Series, date: pd.Timestamp, prior_date: pd.Timestamp) -> float:
    latest = _latest_on_or_before(series, date)
    prior = _latest_on_or_before(series, prior_date)
    if pd.isna(latest) or pd.isna(prior):
        return np.nan
    return latest - prior


def add_regime_features(df: pd.DataFrame, start: str, end: str) -> pd.DataFrame:
    """Append market-regime features to every row by rebalance date."""
    enriched = df.copy()
    if enriched.empty:
        return enriched

    regime = build_regime_feature_frame(
        pd.to_datetime(enriched["rebalance_date"]).dropna().unique(),
        start=start,
        end=end,
    )
    return enriched.merge(regime, on="rebalance_date", how="left")


def build_regime_feature_frame(rebalance_dates: list | np.ndarray, start: str, end: str) -> pd.DataFrame:
    """Build one regime-feature row per rebalance date."""
    if len(rebalance_dates) == 0:
        return pd.DataFrame()

    buffered_start = (pd.Timestamp(start) - pd.Timedelta(days=500)).date().isoformat()
    buffered_end = (pd.Timestamp(end) + pd.Timedelta(days=10)).date().isoformat()

    close = _download_close_prices(["SPY", "^VIX"], buffered_start, buffered_end)
    fred = {
        name: _download_fred_series(series_id, buffered_start, buffered_end)
        for series_id, name in REGIME_FRED_SERIES.items()
    }

    spy = close["SPY"] if "SPY" in close.columns else pd.Series(dtype=float)
    vix = close["^VIX"] if "^VIX" in close.columns else pd.Series(dtype=float)
    dgs10 = fred.get("dgs10", pd.Series(dtype=float))
    dgs2 = fred.get("dgs2", pd.Series(dtype=float))
    fed_funds = fred.get("fed_funds", pd.Series(dtype=float))

    rows = []
    for rdate in sorted(pd.to_datetime(rebalance_dates).dropna().unique()):
        date = pd.Timestamp(rdate)
        rows.append(
            {
                "rebalance_date": date,
                "regime_spy_3m_return": _return_over_observations(spy, date, 63),
                "regime_spy_12m_return": _return_over_observations(spy, date, 252),
                "regime_spy_price_to_200dma": _price_to_moving_average(spy, date, 200),
                "regime_vix_level": _latest_on_or_before(vix, date),
                "regime_vix_3m_change": _change_since_date(
                    vix,
                    date,
                    date - pd.Timedelta(days=92),
                ),
                "regime_yield_curve_10y2y": (
                    _latest_on_or_before(dgs10, date) - _latest_on_or_before(dgs2, date)
                ),
                "regime_fed_funds_rate": _latest_on_or_before(fed_funds, date),
                "regime_fed_funds_12m_change": _change_since_date(
                    fed_funds,
                    date,
                    date - pd.DateOffset(months=12),
                ),
            }
        )

    return pd.DataFrame(rows)

