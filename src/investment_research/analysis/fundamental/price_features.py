"""Compute price features from a normalized OHLCV panel.

**One implementation, two callers.** The offline dataset builders compute these
features for every historical rebalance date; live scoring computes them for
today. If the two ever diverged — a different rolling window, a different
minimum-observation rule, a different definition of "adjusted close" — the
model would be scored on inputs it was never trained on, and nothing in the
test suite would notice, because a training test never runs the live path.

So the function is defined here, below both, and the dataset builders import it
back. It lived in the India bhavcopy dataset module, which is why live scoring
imported a dataset builder.

Missing history is a status, not a zero: an empty or too-short panel returns
`missing_price_history` and NaN features rather than fabricating a momentum of
zero, which would read as "flat" instead of "unknown".
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class PriceFeatureSnapshot:
    features: dict
    as_of_date: pd.Timestamp | None
    adjustment_status: str


def compute_price_feature_snapshot(
    rows: pd.DataFrame,
    as_of_date: pd.Timestamp,
) -> PriceFeatureSnapshot:
    """Compute shared cross-market price features from a normalized price panel.

    Historical US/India builders and live scoring call this function.
    Keeping one implementation prevents rolling-window or minimum-observation
    rules from drifting between training and inference.
    """

    if rows.empty or "effective_close" not in rows.columns:
        return PriceFeatureSnapshot({}, None, "missing_price_history")

    normalized = rows.copy()
    if "date" not in normalized.columns:
        normalized["date"] = pd.to_datetime(normalized.index, errors="coerce")
    normalized["date"] = pd.to_datetime(normalized["date"], errors="coerce")
    normalized = normalized.dropna(subset=["date"]).sort_values("date")
    normalized = normalized.loc[normalized["date"] <= pd.Timestamp(as_of_date)]
    if normalized.empty:
        return PriceFeatureSnapshot({}, None, "missing_price_history")

    close_rows = normalized[["date", "effective_close"]].dropna()
    if close_rows.empty:
        return PriceFeatureSnapshot({}, None, "missing_price_history")
    history = pd.Series(
        close_rows["effective_close"].to_numpy(dtype=float),
        index=pd.to_datetime(close_rows["date"]),
    ).sort_index()
    latest = float(history.iloc[-1])
    latest_date = pd.Timestamp(history.index[-1]).normalize()

    def trailing_return(observations: int) -> float:
        if len(history) <= observations:
            return np.nan
        start_value = float(history.iloc[-observations - 1])
        end_value = float(history.iloc[-1])
        return (end_value / start_value) - 1.0 if start_value > 0 else np.nan

    def trailing_vol(observations: int) -> float:
        returns = history.pct_change().dropna().tail(observations)
        return float(returns.std() * np.sqrt(252)) if len(returns) >= max(5, observations // 4) else np.nan

    def max_drawdown(observations: int) -> float:
        window = history.tail(observations)
        if len(window) < max(10, observations // 4):
            return np.nan
        running_max = window.cummax()
        return float((window / running_max - 1.0).min())

    def dma_gap(observations: int) -> float:
        window = history.tail(observations)
        mean = float(window.mean()) if len(window) >= max(10, observations // 2) else np.nan
        return float(history.iloc[-1] / mean) - 1.0 if mean and mean > 0 else np.nan

    def extreme_gap(observations: int, kind: str) -> float:
        window = history.tail(observations)
        if len(window) < max(10, observations // 4):
            return np.nan
        ref = float(window.max()) if kind == "high" else float(window.min())
        return float(history.iloc[-1] / ref) - 1.0 if ref and ref > 0 else np.nan

    features = {
        "price_close": latest,
        "price_momentum_1m": trailing_return(21),
        "price_momentum_3m": trailing_return(63),
        "price_momentum_6m": trailing_return(126),
        "price_momentum_9m": trailing_return(189),
        "price_momentum_12m": trailing_return(252),
        "price_volatility_1m": trailing_vol(21),
        "price_volatility_3m": trailing_vol(63),
        "price_volatility_6m": trailing_vol(126),
        "price_volatility_12m": trailing_vol(252),
        "price_drawdown_6m": max_drawdown(126),
        "price_drawdown_12m": max_drawdown(252),
        "price_to_50dma": dma_gap(50),
        "price_52w_high_gap": extreme_gap(252, "high"),
        "price_52w_low_gap": extreme_gap(252, "low"),
    }
    if len(history) >= 200 and float(history.tail(200).mean()) > 0:
        features["price_to_200dma"] = float(history.iloc[-1] / history.tail(200).mean()) - 1.0
    else:
        features["price_to_200dma"] = np.nan

    for column, feature in (
        ("volume", "avg_volume_3m"),
        ("delivery_qty", "avg_delivery_qty_3m"),
        ("delivery_pct", "avg_delivery_pct_3m"),
    ):
        if column in normalized.columns:
            values = pd.to_numeric(normalized[column], errors="coerce")
            features[feature] = float(values.tail(63).mean()) if values.notna().any() else np.nan
    if "volume" in normalized.columns:
        volume = pd.to_numeric(normalized["volume"], errors="coerce").dropna()
        recent = float(volume.tail(21).mean()) if len(volume) >= 21 else np.nan
        base = float(volume.tail(252).mean()) if len(volume) >= 63 else np.nan
        features["volume_trend_1m_12m"] = (recent / base - 1.0) if base and base > 0 else np.nan

    status = "unknown"
    if "adjustment_status" in normalized.columns and normalized["adjustment_status"].notna().any():
        status = str(normalized["adjustment_status"].dropna().iloc[-1])
    return PriceFeatureSnapshot(features, latest_date, status)


def normalize_external_price_history(frame: pd.DataFrame | None) -> pd.DataFrame:
    """Normalize a single-ticker OHLCV response for the shared feature engine.

    Providers commonly return either title-case yfinance columns or normalized
    lowercase columns. Adjusted close is preferred when present; otherwise the
    raw close is retained with an explicit status so downstream audits can
    distinguish the weaker input.
    """

    if frame is None or frame.empty:
        return pd.DataFrame()
    rows = frame.copy()
    if isinstance(rows.columns, pd.MultiIndex):
        # A single-ticker yfinance result can still carry a redundant ticker
        # level. Drop only levels with one value; ambiguous multi-ticker input
        # is rejected instead of silently selecting the wrong security.
        for level in range(rows.columns.nlevels - 1, -1, -1):
            if len(rows.columns.get_level_values(level).unique()) == 1:
                rows.columns = rows.columns.droplevel(level)
        if isinstance(rows.columns, pd.MultiIndex):
            raise ValueError("Price history must contain exactly one ticker")

    lookup = {str(column).strip().lower().replace("_", " "): column for column in rows.columns}

    def column(*names: str) -> pd.Series:
        for name in names:
            key = name.strip().lower().replace("_", " ")
            source = lookup.get(key)
            if source is not None:
                return pd.to_numeric(rows[source], errors="coerce")
        return pd.Series(np.nan, index=rows.index, dtype=float)

    date_source = next(
        (lookup.get(name) for name in ("date", "trade date", "timestamp") if lookup.get(name) is not None),
        None,
    )
    if date_source is not None:
        dates = pd.to_datetime(rows[date_source], errors="coerce")
    else:
        dates = pd.to_datetime(rows.index, errors="coerce")

    adjusted = column("adj close", "adjusted close", "effective close")
    close = column("close")
    has_adjusted = adjusted.notna().any()
    normalized = pd.DataFrame(index=rows.index)
    normalized["date"] = dates
    normalized["effective_close"] = adjusted if has_adjusted else close
    normalized["volume"] = column("volume")
    normalized["delivery_qty"] = column("delivery qty", "delivery quantity")
    normalized["delivery_pct"] = column("delivery pct", "delivery percentage")
    normalized["adjustment_status"] = (
        "adjusted_close_provider" if has_adjusted else "raw_close_unadjusted"
    )
    return normalized.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)


__all__ = [
    "PriceFeatureSnapshot",
    "compute_price_feature_snapshot",
    "normalize_external_price_history",
]
