"""Build numerical features for the rule-based market regime classifier."""

from __future__ import annotations

from datetime import date
from typing import Any
import warnings

import numpy as np
import pandas as pd

from investment_research.data.fundamental.market_data import MarketDataService
from investment_research.orchestration.regime.schemas import RegimeFeatures


def _to_float(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)


def _normalize_columns(frame: pd.DataFrame) -> pd.DataFrame:
    if isinstance(frame.columns, pd.MultiIndex):
        if len(frame.columns.levels) > 0 and len(frame.columns.get_level_values(0).unique()) == 1:
            frame = frame.droplevel(0, axis=1)
        elif len(frame.columns.levels) > 1 and len(frame.columns.get_level_values(1).unique()) == 1:
            frame = frame.droplevel(1, axis=1)
    normalized = frame.copy()
    normalized.columns = [str(column).strip().lower().replace(" ", "_") for column in normalized.columns]
    normalized.index = pd.to_datetime(normalized.index)
    return normalized.sort_index()


def _latest_on_or_before(series: pd.Series, as_of_date: str | date | pd.Timestamp | None) -> pd.Series:
    values = series.dropna().sort_index()
    if as_of_date is None:
        return values
    return values[values.index <= pd.Timestamp(as_of_date)]


def _extract_close(frame: pd.DataFrame | None, as_of_date: str | date | pd.Timestamp | None = None) -> pd.Series:
    if frame is None or frame.empty:
        return pd.Series(dtype=float)
    normalized = _normalize_columns(frame)
    for column in ("close", "adj_close", "adjusted_close"):
        if column in normalized.columns:
            return _latest_on_or_before(pd.to_numeric(normalized[column], errors="coerce"), as_of_date)
    if len(normalized.columns) == 1:
        return _latest_on_or_before(pd.to_numeric(normalized.iloc[:, 0], errors="coerce"), as_of_date)
    return pd.Series(dtype=float)


def _return_over_observations(series: pd.Series, observations: int) -> float | None:
    values = series.dropna().sort_index()
    if len(values) <= observations:
        return None
    start = float(values.iloc[-observations - 1])
    end = float(values.iloc[-1])
    if start <= 0:
        return None
    return (end / start) - 1.0


def _drawdown(series: pd.Series, observations: int) -> float | None:
    values = series.dropna().sort_index().tail(observations)
    if values.empty:
        return None
    peak = float(values.max())
    latest = float(values.iloc[-1])
    if peak <= 0:
        return None
    return (latest / peak) - 1.0


def _annualized_volatility(series: pd.Series, observations: int) -> float | None:
    returns = series.dropna().sort_index().pct_change().dropna().tail(observations)
    if len(returns) < 2:
        return None
    return float(returns.std(ddof=0) * np.sqrt(252))


def _compute_adx_14(price_frame: pd.DataFrame | None) -> float | None:
    """
    Compute 14-period ADX using Wilder-style exponential smoothing.

    ADX is returned only when at least 150 OHLC observations are available so
    the smoothed value has a practical warmup period.
    """

    if price_frame is None or price_frame.empty:
        return None
    frame = _normalize_columns(price_frame)
    required = {"high", "low", "close"}
    if not required.issubset(frame.columns):
        return None
    ohlc = frame[["high", "low", "close"]].apply(pd.to_numeric, errors="coerce").dropna()
    if len(ohlc) < 150:
        return None

    high = ohlc["high"]
    low = ohlc["low"]
    close = ohlc["close"]
    previous_close = close.shift(1)

    true_range = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(
        np.where((up_move > down_move) & (up_move > 0), up_move, 0.0),
        index=ohlc.index,
    )
    minus_dm = pd.Series(
        np.where((down_move > up_move) & (down_move > 0), down_move, 0.0),
        index=ohlc.index,
    )

    length = 14
    alpha = 1.0 / length
    atr = true_range.ewm(alpha=alpha, adjust=False, min_periods=length).mean()
    plus_smoothed = plus_dm.ewm(alpha=alpha, adjust=False, min_periods=length).mean()
    minus_smoothed = minus_dm.ewm(alpha=alpha, adjust=False, min_periods=length).mean()

    plus_di = 100.0 * plus_smoothed / atr.replace(0, np.nan)
    minus_di = 100.0 * minus_smoothed / atr.replace(0, np.nan)
    denominator = (plus_di + minus_di).replace(0, np.nan)
    dx = (100.0 * (plus_di - minus_di).abs() / denominator).fillna(0.0)
    adx = dx.ewm(alpha=alpha, adjust=False, min_periods=length).mean().dropna()
    if adx.empty:
        return None
    return float(adx.iloc[-1])


def _filter_vix_threshold_window(values: pd.Series) -> pd.Series:
    """Exclude extreme upside VIX spikes before percentile thresholds."""

    clean = values.dropna().sort_index()
    if len(clean) < 63:
        return clean
    std = float(clean.std(ddof=0))
    if std <= 0.0 or pd.isna(std):
        return clean
    cutoff = float(clean.mean()) + (3.0 * std)
    filtered = clean[clean <= cutoff]
    return filtered if len(filtered) >= 63 else clean


def _vix_thresholds(vix: pd.Series) -> tuple[float, float]:
    values = vix.dropna().sort_index().tail(252)
    if len(values) >= 63:
        filtered = _filter_vix_threshold_window(values)
        return float(filtered.quantile(0.33)), float(filtered.quantile(0.67))
    return 15.0, 25.0


def _latest_macro_value(macro_frame: pd.DataFrame, column: str) -> float | None:
    if column not in macro_frame.columns:
        return None
    values = pd.to_numeric(macro_frame[column], errors="coerce").dropna().sort_index()
    if values.empty:
        return None
    return float(values.iloc[-1])


def _macro_rate_change_6m(macro_frame: pd.DataFrame) -> float | None:
    direct = _latest_macro_value(macro_frame, "rate_change_6m")
    if direct is not None:
        return direct
    column = "fed_funds" if "fed_funds" in macro_frame.columns else "FEDFUNDS"
    if column not in macro_frame.columns:
        return None
    series = pd.to_numeric(macro_frame[column], errors="coerce").dropna().sort_index()
    if series.empty:
        return None
    latest_date = pd.Timestamp(series.index[-1])
    prior_values = series[series.index <= latest_date - pd.DateOffset(months=6)]
    if prior_values.empty:
        return None
    return float(series.iloc[-1] - prior_values.iloc[-1])


def _macro_yield_curve_slope(macro_frame: pd.DataFrame) -> float | None:
    direct = _latest_macro_value(macro_frame, "yield_curve_slope")
    if direct is not None:
        return direct
    dgs10_column = "dgs10" if "dgs10" in macro_frame.columns else "DGS10"
    dgs2_column = "dgs2" if "dgs2" in macro_frame.columns else "DGS2"
    dgs10 = _latest_macro_value(macro_frame, dgs10_column)
    dgs2 = _latest_macro_value(macro_frame, dgs2_column)
    if dgs10 is None or dgs2 is None:
        return None
    return dgs10 - dgs2


def _fetch_market_data_frames(
    benchmark_symbol: str,
    vix_symbol: str,
    as_of_date: str | date | pd.Timestamp | None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    market_data = MarketDataService().get_regime_inputs(
        as_of_date=as_of_date,
        benchmark_symbol=benchmark_symbol,
        vix_symbol=vix_symbol,
        include_macro=False,
    )
    return market_data.price_frame, market_data.vix_frame


def build_regime_features(
    as_of_date: str | date | pd.Timestamp | None = None,
    benchmark_symbol: str = "SPY",
    vix_symbol: str = "^VIX",
    price_frame: pd.DataFrame | None = None,
    vix_frame: pd.DataFrame | None = None,
    macro_frame: pd.DataFrame | None = None,
    fetch_live: bool = False,
) -> RegimeFeatures:
    """Build regime features from injected frames, or live data when requested."""

    if fetch_live and price_frame is None and vix_frame is None:
        warnings.warn(
            "build_regime_features(fetch_live=True) is deprecated; use MarketDataService "
            "and pass price_frame/vix_frame/macro_frame explicitly.",
            DeprecationWarning,
            stacklevel=2,
        )
        price_frame, vix_frame = _fetch_market_data_frames(benchmark_symbol, vix_symbol, as_of_date)

    close = _extract_close(price_frame, as_of_date)
    vix = _extract_close(vix_frame, as_of_date)
    feature_values: dict[str, float | None] = {
        "index_return_3m": _return_over_observations(close, 63),
        "index_return_6m": _return_over_observations(close, 126),
        "drawdown_6m": _drawdown(close, 126),
        "index_volatility_3m": _annualized_volatility(close, 63),
        "adx_14": _compute_adx_14(price_frame),
        "vix_level": _to_float(vix.iloc[-1]) if not vix.empty else None,
        "vix_low_threshold": None,
        "vix_high_threshold": None,
        "rate_change_6m": None,
        "yield_curve_slope": None,
        "sector_breadth": None,
    }

    if not vix.empty:
        low, high = _vix_thresholds(vix)
        feature_values["vix_low_threshold"] = low
        feature_values["vix_high_threshold"] = high

    if macro_frame is not None and not macro_frame.empty:
        macro = macro_frame.copy()
        macro.index = pd.to_datetime(macro.index)
        if as_of_date is not None:
            macro = macro[macro.index <= pd.Timestamp(as_of_date)]
        feature_values["yield_curve_slope"] = _macro_yield_curve_slope(macro)
        feature_values["rate_change_6m"] = _macro_rate_change_6m(macro)

    return RegimeFeatures(**feature_values)
