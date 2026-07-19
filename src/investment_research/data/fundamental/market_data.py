"""Cached market-data connector for regime and model feature inputs."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from investment_research.paths import CACHE_ROOT

log = logging.getLogger(__name__)

REGIME_FRED_SERIES = {
    "DGS10": "dgs10",
    "DGS2": "dgs2",
    "FEDFUNDS": "fed_funds",
}


@dataclass
class RegimeMarketData:
    """Prepared market-data frames consumed by the regime classifier."""

    price_frame: pd.DataFrame
    vix_frame: pd.DataFrame
    macro_frame: pd.DataFrame | None = None
    source_status: dict[str, str] = field(default_factory=dict)
    fetched_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def _default_cache_dir() -> Path:
    return CACHE_ROOT / "market_data"


def _sanitize_cache_key(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", value.strip())
    return normalized.strip("_") or "unknown"


def _to_timestamp(value: str | date | pd.Timestamp) -> pd.Timestamp:
    return pd.Timestamp(value).normalize()


def _date_text(value: str | date | pd.Timestamp) -> str:
    return _to_timestamp(value).date().isoformat()


def _normalize_price_frame(frame: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Normalize yfinance output for a single symbol into an OHLC frame."""

    if frame is None or frame.empty:
        return pd.DataFrame()

    normalized = frame.copy()
    if isinstance(normalized.columns, pd.MultiIndex):
        level_values = [set(map(str, normalized.columns.get_level_values(level))) for level in range(normalized.columns.nlevels)]
        if symbol in level_values[-1]:
            normalized = normalized.xs(symbol, axis=1, level=normalized.columns.nlevels - 1)
        elif symbol in level_values[0]:
            normalized = normalized.xs(symbol, axis=1, level=0)
        elif normalized.columns.nlevels == 2 and len(normalized.columns.get_level_values(1).unique()) == 1:
            normalized = normalized.droplevel(1, axis=1)
        elif normalized.columns.nlevels == 2 and len(normalized.columns.get_level_values(0).unique()) == 1:
            normalized = normalized.droplevel(0, axis=1)

    column_map = {
        str(column).strip().lower().replace("_", " "): column
        for column in normalized.columns
    }
    selected = pd.DataFrame(index=pd.to_datetime(normalized.index))
    for canonical in ("Open", "High", "Low", "Close", "Adj Close", "Volume"):
        source = column_map.get(canonical.lower())
        if source is not None:
            selected[canonical] = pd.to_numeric(normalized[source], errors="coerce")

    if selected.empty and len(normalized.columns) == 1:
        selected["Close"] = pd.to_numeric(normalized.iloc[:, 0], errors="coerce")
    return selected.sort_index().dropna(how="all")


def _read_fred_series_from_csv(
    series_id: str,
    start: str | date | pd.Timestamp,
    end: str | date | pd.Timestamp,
    *,
    read_csv: Callable[..., pd.DataFrame] = pd.read_csv,
) -> pd.Series:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    frame = read_csv(url)
    if "observation_date" not in frame.columns or series_id not in frame.columns:
        return pd.Series(dtype=float)

    frame["observation_date"] = pd.to_datetime(frame["observation_date"], errors="coerce")
    values = pd.to_numeric(frame[series_id].replace(".", np.nan), errors="coerce")
    series = pd.Series(values.to_numpy(dtype=float), index=frame["observation_date"])
    start_ts = _to_timestamp(start)
    end_ts = _to_timestamp(end)
    return series[(series.index >= start_ts) & (series.index <= end_ts)].dropna().sort_index()


def _rate_change_6m(fed_funds: pd.Series, as_of_date: pd.Timestamp) -> float:
    latest = fed_funds[fed_funds.index <= as_of_date]
    prior = fed_funds[fed_funds.index <= as_of_date - pd.DateOffset(months=6)]
    if latest.empty or prior.empty:
        return np.nan
    return float(latest.iloc[-1] - prior.iloc[-1])


def _build_macro_frame(series_by_name: dict[str, pd.Series]) -> pd.DataFrame:
    frame = pd.DataFrame(series_by_name).sort_index().ffill()
    if frame.empty:
        return pd.DataFrame(columns=["dgs10", "dgs2", "fed_funds", "yield_curve_slope", "rate_change_6m"])

    if "dgs10" in frame.columns and "dgs2" in frame.columns:
        frame["yield_curve_slope"] = frame["dgs10"] - frame["dgs2"]
    else:
        frame["yield_curve_slope"] = np.nan

    if "fed_funds" in frame.columns:
        fed_funds = frame["fed_funds"].dropna().sort_index()
        frame["rate_change_6m"] = [_rate_change_6m(fed_funds, pd.Timestamp(index_value)) for index_value in frame.index]
    else:
        frame["rate_change_6m"] = np.nan
    return frame


def download_fred_series(
    series_id: str,
    start: str | date | pd.Timestamp,
    end: str | date | pd.Timestamp,
    *,
    read_csv: Callable[..., pd.DataFrame] = pd.read_csv,
) -> pd.Series:
    """Download a FRED series without using the cache."""

    try:
        return _read_fred_series_from_csv(series_id, start, end, read_csv=read_csv)
    except Exception as exc:
        log.warning("FRED download failed for %s: %s", series_id, exc)
        return pd.Series(dtype=float)


def fetch_fred_macro_frame(
    start: str | date | pd.Timestamp,
    end: str | date | pd.Timestamp,
    *,
    read_csv: Callable[..., pd.DataFrame] = pd.read_csv,
) -> pd.DataFrame:
    """Fetch regime macro series without using the cache."""

    series = {
        name: download_fred_series(series_id, start, end, read_csv=read_csv)
        for series_id, name in REGIME_FRED_SERIES.items()
    }
    return _build_macro_frame(series)


class MarketDataService:
    """Fetch and cache reusable market data for regime and model features."""

    def __init__(
        self,
        cache_dir: str | Path | None = None,
        *,
        yfinance_client: Any | None = None,
        read_csv: Callable[..., pd.DataFrame] = pd.read_csv,
        now_func: Callable[[], datetime] | None = None,
        price_ttl_days: int = 1,
        fred_ttl_days: int = 1,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir is not None else _default_cache_dir()
        self.yfinance_client = yfinance_client
        self.read_csv = read_csv
        self.now_func = now_func or (lambda: datetime.now(timezone.utc))
        self.price_ttl_days = price_ttl_days
        self.fred_ttl_days = fred_ttl_days
        self.last_source_status: dict[str, str] = {}

    def _cache_path(self, namespace: str, key: str, start: str | date | pd.Timestamp, end: str | date | pd.Timestamp) -> Path:
        filename = f"{namespace}_{_sanitize_cache_key(key)}_{_date_text(start)}_{_date_text(end)}.parquet"
        return self.cache_dir / filename

    def _is_fresh(self, path: Path, ttl_days: int) -> bool:
        if not path.exists():
            return False
        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        return (self.now_func() - modified).total_seconds() <= ttl_days * 86400

    def _read_frame_cache(self, path: Path, ttl_days: int) -> pd.DataFrame | None:
        if not self._is_fresh(path, ttl_days):
            return None
        try:
            frame = pd.read_parquet(path)
        except Exception as exc:
            log.warning("Market data cache read failed for %s: %s", path, exc)
            return None
        frame.index = pd.to_datetime(frame.index)
        return frame.sort_index()

    def _write_frame_cache(self, path: Path, frame: pd.DataFrame) -> None:
        if frame.empty:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            frame.to_parquet(path)
        except Exception as exc:
            log.warning("Market data cache write failed for %s: %s", path, exc)

    def _resolve_yfinance_client(self) -> Any:
        if self.yfinance_client is not None:
            return self.yfinance_client
        import yfinance  # type: ignore

        return yfinance

    def _download_price_history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        client = self._resolve_yfinance_client()
        if not hasattr(client, "download"):
            raise TypeError("yfinance client must expose download().")
        raw = client.download(symbol, start=start, end=end, progress=False, auto_adjust=False)
        return _normalize_price_frame(raw, symbol)

    def fetch_price_history(
        self,
        symbol: str,
        start: str | date | pd.Timestamp,
        end: str | date | pd.Timestamp,
    ) -> pd.DataFrame:
        """Fetch one symbol's OHLC history, using the local cache when possible."""

        start_text = _date_text(start)
        end_text = _date_text(end)
        status_key = f"price:{symbol}"
        cache_path = self._cache_path("yfinance", symbol, start_text, end_text)
        cached = self._read_frame_cache(cache_path, self.price_ttl_days)
        if cached is not None:
            self.last_source_status[status_key] = "cache"
            return cached

        try:
            frame = self._download_price_history(symbol, start_text, end_text)
        except Exception as exc:
            log.warning("yfinance download failed for %s: %s", symbol, exc)
            self.last_source_status[status_key] = "error"
            return pd.DataFrame()

        self.last_source_status[status_key] = "fetched" if not frame.empty else "empty"
        self._write_frame_cache(cache_path, frame)
        return frame

    def fetch_fred_series(
        self,
        series_id: str,
        start: str | date | pd.Timestamp,
        end: str | date | pd.Timestamp,
    ) -> pd.Series:
        """Fetch one FRED series, using the local cache when possible."""

        start_text = _date_text(start)
        end_text = _date_text(end)
        status_key = f"fred:{series_id}"
        cache_path = self._cache_path("fred", series_id, start_text, end_text)
        cached = self._read_frame_cache(cache_path, self.fred_ttl_days)
        if cached is not None and "value" in cached.columns:
            self.last_source_status[status_key] = "cache"
            return pd.to_numeric(cached["value"], errors="coerce").dropna().sort_index()

        try:
            series = _read_fred_series_from_csv(series_id, start_text, end_text, read_csv=self.read_csv)
        except Exception as exc:
            log.warning("FRED download failed for %s: %s", series_id, exc)
            self.last_source_status[status_key] = "error"
            return pd.Series(dtype=float)

        self.last_source_status[status_key] = "fetched" if not series.empty else "empty"
        if not series.empty:
            self._write_frame_cache(cache_path, pd.DataFrame({"value": series}))
        return series

    def fetch_regime_macro_frame(
        self,
        start: str | date | pd.Timestamp,
        end: str | date | pd.Timestamp,
    ) -> pd.DataFrame:
        """Fetch and derive DGS10/DGS2/FEDFUNDS macro inputs for regime rules."""

        series = {
            name: self.fetch_fred_series(series_id, start, end)
            for series_id, name in REGIME_FRED_SERIES.items()
        }
        return _build_macro_frame(series)

    def get_regime_inputs(
        self,
        as_of_date: str | date | pd.Timestamp | None = None,
        *,
        benchmark_symbol: str = "SPY",
        vix_symbol: str = "^VIX",
        include_macro: bool = False,
        lookback_days: int = 520,
        macro_lookback_months: int = 18,
    ) -> RegimeMarketData:
        """Return normalized frames needed by the regime classifier."""

        self.last_source_status = {}
        end = _to_timestamp(as_of_date) + pd.Timedelta(days=1) if as_of_date is not None else pd.Timestamp.today().normalize()
        price_start = end - pd.Timedelta(days=lookback_days)
        macro_start = end - pd.DateOffset(months=macro_lookback_months)

        price_frame = self.fetch_price_history(benchmark_symbol, price_start, end)
        vix_frame = self.fetch_price_history(vix_symbol, price_start, end)
        macro_frame = self.fetch_regime_macro_frame(macro_start, end) if include_macro else None
        return RegimeMarketData(
            price_frame=price_frame,
            vix_frame=vix_frame,
            macro_frame=macro_frame,
            source_status=dict(self.last_source_status),
            fetched_at=self.now_func().isoformat(),
        )
