"""File-backed stores for the India bhavcopy LambdaMART build.

The classes in this module consume normalized local CSV/parquet files. They do
not scrape NSE/BSE directly; download/parsing jobs can populate these stores
without changing the dataset assembler.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd


DATE_COLUMNS = ("date", "trade_date", "timestamp", "TIMESTAMP")
TICKER_COLUMNS = ("ticker", "symbol", "SYMBOL", "nse_symbol", "NSE_SYMBOL")
ISIN_COLUMNS = ("isin", "ISIN", "isin_code", "ISIN Code")


def read_table(path: str | Path | None) -> pd.DataFrame:
    """Read a CSV/parquet table, returning an empty frame for missing paths."""
    if not path:
        return pd.DataFrame()
    table_path = Path(path).expanduser().resolve()
    if not table_path.exists():
        raise FileNotFoundError(f"Input table not found: {table_path}")
    suffix = table_path.suffix.lower()
    if suffix == ".parquet":
        return pd.read_parquet(table_path)
    if suffix in {".csv", ".txt"}:
        return pd.read_csv(table_path)
    raise ValueError(f"Unsupported table format for {table_path}. Use parquet or csv.")


def _first_column(frame: pd.DataFrame, candidates: tuple[str, ...]) -> Optional[str]:
    lower = {str(column).strip().lower(): column for column in frame.columns}
    for candidate in candidates:
        if candidate in frame.columns:
            return candidate
        lowered = candidate.strip().lower()
        if lowered in lower:
            return lower[lowered]
    return None


def _normalize_symbol(value: object) -> str:
    text = str(value or "").strip().upper()
    if not text or text == "NAN":
        return ""
    for suffix in (".NS", ".NSE"):
        if text.endswith(suffix):
            return text[: -len(suffix)]
    return text


def _ticker_from_symbol(value: object) -> str:
    symbol = _normalize_symbol(value)
    if not symbol:
        return ""
    if symbol.endswith((".BO", ".BSE")):
        return symbol
    return f"{symbol}.NS"


def _coerce_numeric(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    for column in columns:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


def _value_on_or_before(series: pd.Series, date: pd.Timestamp) -> tuple[float, pd.Timestamp | None]:
    values = series.dropna().sort_index()
    values = values[values.index <= pd.Timestamp(date)]
    if values.empty:
        return np.nan, None
    return float(values.iloc[-1]), pd.Timestamp(values.index[-1])


def _return_between(series: pd.Series, start_date: pd.Timestamp, observations: int) -> tuple[float, pd.Timestamp | None, pd.Timestamp | None]:
    values = series.dropna().sort_index()
    if values.empty:
        return np.nan, None, None
    start_idx = values.index.searchsorted(pd.Timestamp(start_date))
    end_idx = start_idx + int(observations)
    if start_idx >= len(values) or end_idx >= len(values):
        return np.nan, None, None
    start_value = float(values.iloc[start_idx])
    end_value = float(values.iloc[end_idx])
    if start_value <= 0:
        return np.nan, None, None
    return (end_value / start_value) - 1.0, pd.Timestamp(values.index[start_idx]), pd.Timestamp(values.index[end_idx])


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


class CorporateActionStore:
    """Optional normalized corporate-action adjustment factor table."""

    def __init__(self, path: str | Path | None = None):
        frame = read_table(path)
        self.path = str(path or "")
        self.frame = self._normalize(frame) if not frame.empty else pd.DataFrame()

    @staticmethod
    def _normalize(frame: pd.DataFrame) -> pd.DataFrame:
        normalized = frame.copy()
        date_col = _first_column(normalized, DATE_COLUMNS + ("ex_date", "effective_date"))
        if not date_col:
            raise ValueError("Corporate actions table must include date/ex_date/effective_date.")
        normalized["date"] = pd.to_datetime(normalized[date_col], errors="coerce")

        ticker_col = _first_column(normalized, TICKER_COLUMNS)
        isin_col = _first_column(normalized, ISIN_COLUMNS)
        if ticker_col:
            normalized["ticker"] = normalized[ticker_col].map(_ticker_from_symbol)
            normalized["nse_symbol"] = normalized[ticker_col].map(_normalize_symbol)
        else:
            normalized["ticker"] = ""
            normalized["nse_symbol"] = ""
        normalized["isin"] = normalized[isin_col].astype(str).str.strip() if isin_col else ""

        factor_col = _first_column(normalized, ("adjustment_factor", "factor", "cum_factor", "cumulative_factor"))
        if factor_col:
            normalized["adjustment_factor"] = pd.to_numeric(normalized[factor_col], errors="coerce")
        else:
            normalized["adjustment_factor"] = np.nan
        return normalized.dropna(subset=["date"]).sort_values(["ticker", "isin", "date"]).reset_index(drop=True)

    def has_adjustments(self) -> bool:
        return not self.frame.empty and self.frame["adjustment_factor"].notna().any()

    def factor_series_for(self, ticker: str, isin: str = "") -> pd.Series:
        if not self.has_adjustments():
            return pd.Series(dtype=float)
        mask = pd.Series(False, index=self.frame.index)
        if ticker:
            mask = mask | self.frame["ticker"].eq(ticker)
        if isin:
            mask = mask | self.frame["isin"].eq(isin)
        rows = self.frame.loc[mask, ["date", "adjustment_factor"]].dropna()
        if rows.empty:
            return pd.Series(dtype=float)
        return pd.Series(rows["adjustment_factor"].to_numpy(dtype=float), index=pd.to_datetime(rows["date"])).sort_index()


class BhavcopyPriceStore:
    """Adjusted/adjustable bhavcopy price panel with label and feature helpers."""

    def __init__(self, path: str | Path, corporate_actions: CorporateActionStore | None = None):
        self.path = str(path)
        self.corporate_actions = corporate_actions or CorporateActionStore(None)
        self.frame = self._normalize(read_table(path))
        self._series_cache: dict[str, pd.Series] = {}
        # one-time per-ticker partition so per-(ticker,date) lookups are O(1)
        # instead of scanning the full frame on every call.
        self._frame_by_ticker: dict[str, pd.DataFrame] = {
            str(t): g for t, g in self.frame.groupby("ticker", sort=False)
        }

    def _ticker_frame(self, ticker: str) -> pd.DataFrame:
        return self._frame_by_ticker.get(ticker, self.frame.iloc[0:0])

    def _normalize(self, frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            raise ValueError("Bhavcopy price table is empty.")
        normalized = frame.copy()
        date_col = _first_column(normalized, DATE_COLUMNS)
        symbol_col = _first_column(normalized, TICKER_COLUMNS)
        isin_col = _first_column(normalized, ISIN_COLUMNS)
        if not date_col or not symbol_col:
            raise ValueError("Bhavcopy price table must include date and symbol/ticker columns.")

        normalized["date"] = pd.to_datetime(normalized[date_col], errors="coerce")
        normalized["nse_symbol"] = normalized[symbol_col].map(_normalize_symbol)
        normalized["ticker"] = normalized[symbol_col].map(_ticker_from_symbol)
        normalized["isin"] = normalized[isin_col].astype(str).str.strip() if isin_col else ""

        column_aliases = {
            "open": ("open", "OPEN"),
            "high": ("high", "HIGH"),
            "low": ("low", "LOW"),
            "close": ("close", "CLOSE"),
            "adj_close": ("adj_close", "adjusted_close", "ADJ_CLOSE", "Adj Close"),
            "volume": ("volume", "TOTTRDQTY", "tottrdqty", "traded_quantity"),
            "delivery_qty": ("delivery_qty", "DELIV_QTY", "deliverable_qty"),
            "delivery_pct": ("delivery_pct", "DELIV_PER", "deliverable_pct"),
        }
        for target, aliases in column_aliases.items():
            source = _first_column(normalized, aliases)
            if source and source != target:
                normalized[target] = normalized[source]
            elif not source and target not in normalized.columns:
                normalized[target] = np.nan
        normalized = _coerce_numeric(normalized, list(column_aliases))

        if normalized["adj_close"].notna().any():
            normalized["effective_close"] = normalized["adj_close"]
            normalized["adjustment_status"] = "adjusted_close_from_price_store"
        else:
            normalized["effective_close"] = normalized["close"]
            normalized["adjustment_status"] = "raw_close_unadjusted"
            normalized["adjustment_factor"] = np.nan
            if self.corporate_actions.has_adjustments():
                for _, group in normalized.groupby("ticker", sort=False):
                    ticker = str(group["ticker"].iloc[0])
                    isin = str(group["isin"].dropna().iloc[0]) if group["isin"].notna().any() else ""
                    factor_series = self.corporate_actions.factor_series_for(ticker, isin=isin)
                    if factor_series.empty:
                        continue
                    dates = pd.to_datetime(group["date"])
                    factors = factor_series.reindex(dates, method="ffill")
                    valid = factors.notna()
                    if not valid.any():
                        continue
                    valid_index = group.index[valid.to_numpy()]
                    normalized.loc[valid_index, "adjustment_factor"] = factors.loc[valid].to_numpy(dtype=float)
                    normalized.loc[valid_index, "effective_close"] = (
                        normalized.loc[valid_index, "close"].astype(float)
                        * normalized.loc[valid_index, "adjustment_factor"].astype(float)
                    )
                    normalized.loc[valid_index, "adjustment_status"] = "adjusted_close_from_corporate_action_factor"

        normalized = normalized.dropna(subset=["date", "ticker"]).sort_values(["ticker", "date"])
        normalized = normalized.drop_duplicates(subset=["ticker", "date"], keep="last").reset_index(drop=True)
        return normalized

    def available_tickers(self) -> list[str]:
        return sorted(self.frame.loc[self.frame["effective_close"].notna(), "ticker"].unique().tolist())

    def price_series(self, ticker: str) -> pd.Series:
        if ticker in self._series_cache:
            return self._series_cache[ticker]
        rows = self._ticker_frame(ticker)[["date", "effective_close"]].dropna()
        series = pd.Series(rows["effective_close"].to_numpy(dtype=float), index=pd.to_datetime(rows["date"])).sort_index()
        self._series_cache[ticker] = series
        return series

    def metadata_for(self, ticker: str) -> dict:
        rows = self._ticker_frame(ticker)
        if rows.empty:
            return {}
        row = rows.iloc[-1]
        return {
            "ticker": ticker,
            "nse_symbol": row.get("nse_symbol", ""),
            "isin": row.get("isin", ""),
            "exchange": "NSE",
        }

    def forward_return(self, ticker: str, from_date: pd.Timestamp, observations: int) -> tuple[float, pd.Timestamp | None, pd.Timestamp | None]:
        return _return_between(self.price_series(ticker), from_date, observations)

    def feature_snapshot(self, ticker: str, as_of_date: pd.Timestamp) -> PriceFeatureSnapshot:
        return compute_price_feature_snapshot(self._ticker_frame(ticker), as_of_date)


class BenchmarkStore:
    """Fixed benchmark level series, for example Nifty 500."""

    def __init__(self, path: str | Path, benchmark_name: str = "nifty500"):
        self.path = str(path)
        self.benchmark_name = benchmark_name
        self.frame = self._normalize(read_table(path), benchmark_name=benchmark_name)
        self.series = pd.Series(
            self.frame["level"].to_numpy(dtype=float),
            index=pd.to_datetime(self.frame["date"]),
            name=benchmark_name,
        ).dropna().sort_index()

    @staticmethod
    def _normalize(frame: pd.DataFrame, benchmark_name: str) -> pd.DataFrame:
        if frame.empty:
            raise ValueError("Benchmark table is empty.")
        normalized = frame.copy()
        date_col = _first_column(normalized, DATE_COLUMNS)
        level_col = _first_column(normalized, ("level", "close", "adj_close", "adjusted_close", "CLOSE"))
        name_col = _first_column(normalized, ("benchmark", "benchmark_name", "index_name", "symbol", "name"))
        if not date_col or not level_col:
            raise ValueError("Benchmark table must include date and level/close columns.")
        if name_col:
            wanted = str(benchmark_name).lower()
            names = normalized[name_col].fillna("").astype(str).str.lower()
            subset = normalized.loc[names.eq(wanted) | names.str.replace(" ", "", regex=False).eq(wanted)]
            if not subset.empty:
                normalized = subset
        normalized["date"] = pd.to_datetime(normalized[date_col], errors="coerce")
        normalized["level"] = pd.to_numeric(normalized[level_col], errors="coerce")
        return normalized.dropna(subset=["date", "level"]).sort_values("date").drop_duplicates("date", keep="last")

    def forward_return(self, from_date: pd.Timestamp, observations: int) -> tuple[float, pd.Timestamp | None, pd.Timestamp | None]:
        return _return_between(self.series, from_date, observations)


class PITMembershipStore:
    """Point-in-time index membership keyed by ticker/ISIN/symbol."""

    def __init__(self, path: str | Path, default_index_name: str = "NIFTY 500"):
        self.path = str(path)
        self.default_index_name = default_index_name
        self.frame = self._normalize(read_table(path), default_index_name=default_index_name)

    @staticmethod
    def _normalize(frame: pd.DataFrame, default_index_name: str) -> pd.DataFrame:
        if frame.empty:
            raise ValueError("PIT membership table is empty.")
        normalized = frame.copy()
        ticker_col = _first_column(normalized, TICKER_COLUMNS)
        isin_col = _first_column(normalized, ISIN_COLUMNS)
        from_col = _first_column(normalized, ("effective_from", "from", "start_date", "start"))
        to_col = _first_column(normalized, ("effective_to", "to", "end_date", "end"))
        index_col = _first_column(normalized, ("index_name", "index", "membership", "index_membership"))
        if not from_col:
            raise ValueError("PIT membership table must include effective_from/start_date.")
        if not ticker_col and not isin_col:
            raise ValueError("PIT membership table must include ticker/symbol or ISIN.")

        normalized["effective_from"] = pd.to_datetime(normalized[from_col], errors="coerce")
        normalized["effective_to"] = pd.to_datetime(normalized[to_col], errors="coerce") if to_col else pd.NaT
        normalized["index_name"] = normalized[index_col].fillna(default_index_name).astype(str) if index_col else default_index_name
        normalized["ticker"] = normalized[ticker_col].map(_ticker_from_symbol) if ticker_col else ""
        normalized["nse_symbol"] = normalized[ticker_col].map(_normalize_symbol) if ticker_col else ""
        normalized["isin"] = normalized[isin_col].astype(str).str.strip() if isin_col else ""

        for source, target in (
            ("company_name", "company_name"),
            ("sector", "sector"),
            ("industry", "industry"),
            ("bse_code", "bse_code"),
            ("source_sector", "source_sector"),
        ):
            source_col = _first_column(normalized, (source, source.upper(), source.title()))
            normalized[target] = normalized[source_col] if source_col else ""

        return normalized.dropna(subset=["effective_from"]).sort_values(["ticker", "isin", "effective_from"]).reset_index(drop=True)

    def eligible_rows(self, as_of_date: pd.Timestamp, tickers: list[str] | None = None) -> pd.DataFrame:
        date = pd.Timestamp(as_of_date)
        rows = self.frame.loc[
            (self.frame["effective_from"] <= date)
            & (self.frame["effective_to"].isna() | (self.frame["effective_to"] > date))
        ].copy()
        if tickers is not None:
            rows = rows.loc[rows["ticker"].isin(set(tickers))]
        return rows

    def metadata_for(self, ticker: str, as_of_date: pd.Timestamp) -> dict:
        rows = self.eligible_rows(as_of_date, [ticker])
        if rows.empty:
            return {}
        row = rows.sort_values("effective_from").iloc[-1]
        return {
            "ticker": ticker,
            "isin": row.get("isin", ""),
            "nse_symbol": row.get("nse_symbol", ""),
            "bse_code": row.get("bse_code", ""),
            "company_name": row.get("company_name", ""),
            "sector": row.get("sector", "") or "Unknown",
            "industry": row.get("industry", ""),
            "source_sector": row.get("source_sector", ""),
            "index_membership": row.get("index_name", self.default_index_name),
            "membership_effective_from": row.get("effective_from", pd.NaT),
            "membership_effective_to": row.get("effective_to", pd.NaT),
            # The normalized membership history becomes usable on its effective
            # date. Keeping this explicit lets phase-panel validation prove the
            # sector/universe join did not see a future constituent record.
            "membership_available_at": row.get("effective_from", pd.NaT),
            "sector_as_of_date": row.get("effective_from", pd.NaT),
            "sector_available_at": row.get("effective_from", pd.NaT),
        }
