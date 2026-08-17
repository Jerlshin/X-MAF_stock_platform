"""Cached market-data connector for regime and model feature inputs."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from investment_research.platform.paths import CACHE_ROOT

# Which FRED series is the ten-year yield is reference data, not transport, and
# it already had a home in `data/reference/benchmarks.py`. A byte-identical
# second copy lived here until the 2026-08-17 audit; two maps meant a series
# added for the regime features could be fetched by one caller and missing for
# the other. Re-exported because callers have always read it from this module.
from investment_research.data.reference.benchmarks import (  # noqa: F401
    REGIME_FRED_SERIES,
)

log = logging.getLogger(__name__)

MARKET_REGIME_SYMBOLS = {
    "US": {"benchmark": "SPY", "volatility": "^VIX", "macro_provider": "fred"},
    "INDIA": {"benchmark": "^NSEI", "volatility": "^INDIAVIX", "macro_provider": "rbi"},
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


def _normalized_market(value: str | None) -> str:
    market = str(value or "US").strip().upper()
    return {"IN": "INDIA", "NSE": "INDIA", "USA": "US"}.get(market, market)


def regime_symbols_for_market(market: str | None) -> dict[str, str]:
    """Return explicit market-native symbols and macro provider configuration."""

    normalized = _normalized_market(market)
    try:
        return dict(MARKET_REGIME_SYMBOLS[normalized])
    except KeyError as exc:
        raise ValueError(f"Unsupported regime market: {market!r}") from exc


def _find_column(frame: pd.DataFrame, aliases: tuple[str, ...]) -> str | None:
    normalized = {
        str(column).strip().lower().replace(" ", "_").replace("-", "_"): str(column)
        for column in frame.columns
    }
    for alias in aliases:
        if alias in normalized:
            return normalized[alias]
    return None


def read_rbi_macro_frame(
    path: str | Path,
    start: str | date | pd.Timestamp,
    end: str | date | pd.Timestamp,
) -> pd.DataFrame:
    """Read an RBI/DBIE export without silently substituting US macro data.

    The file may contain just the policy repo rate. Ten-year and two-year
    government yields are optional; when present they enable the macro-growth
    curve classification. Expected aliases are documented in the README.
    """

    source = Path(path).expanduser()
    frame = pd.read_csv(source)
    date_column = _find_column(frame, ("date", "observation_date", "effective_date"))
    repo_column = _find_column(frame, ("repo_rate", "policy_repo_rate", "policy_rate"))
    if date_column is None or repo_column is None:
        raise ValueError("RBI macro CSV requires date and repo_rate columns.")

    index = pd.to_datetime(frame[date_column], errors="coerce")
    macro = pd.DataFrame(index=index)
    macro["repo_rate"] = pd.to_numeric(frame[repo_column], errors="coerce").to_numpy()

    ten_year_column = _find_column(
        frame,
        ("ten_year_yield", "10y_yield", "india_10y_yield", "gsec_10y_yield"),
    )
    two_year_column = _find_column(
        frame,
        ("two_year_yield", "2y_yield", "india_2y_yield", "gsec_2y_yield"),
    )
    if ten_year_column is not None:
        macro["india_10y_yield"] = pd.to_numeric(frame[ten_year_column], errors="coerce").to_numpy()
    if two_year_column is not None:
        macro["india_2y_yield"] = pd.to_numeric(frame[two_year_column], errors="coerce").to_numpy()

    macro = macro[~macro.index.isna()].sort_index().dropna(how="all")
    start_ts = _to_timestamp(start)
    end_ts = _to_timestamp(end)
    macro = macro[(macro.index >= start_ts) & (macro.index <= end_ts)]
    if macro.empty:
        return macro

    repo = macro["repo_rate"].dropna().sort_index()
    macro["rate_change_6m"] = [
        _rate_change_6m(repo, pd.Timestamp(index_value)) for index_value in macro.index
    ]
    if {"india_10y_yield", "india_2y_yield"}.issubset(macro.columns):
        macro["yield_curve_slope"] = macro["india_10y_yield"] - macro["india_2y_yield"]
    else:
        macro["yield_curve_slope"] = np.nan
    return macro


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
        fmp_client: Any | None = None,
        read_csv: Callable[..., pd.DataFrame] = pd.read_csv,
        now_func: Callable[[], datetime] | None = None,
        price_ttl_days: int = 1,
        fred_ttl_days: int = 1,
        india_macro_path: str | Path | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir is not None else _default_cache_dir()
        self.yfinance_client = yfinance_client
        self.fmp_client = fmp_client
        self._fmp_environment_checked = fmp_client is not None
        self.read_csv = read_csv
        self.now_func = now_func or (lambda: datetime.now(timezone.utc))
        self.price_ttl_days = price_ttl_days
        self.fred_ttl_days = fred_ttl_days
        configured_india_macro = india_macro_path or os.getenv("INVESTMENT_RESEARCH_INDIA_MACRO_PATH")
        self.india_macro_path = Path(configured_india_macro).expanduser() if configured_india_macro else None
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

    def _resolve_fmp_client(self) -> Any | None:
        if not self._fmp_environment_checked:
            from investment_research.data.acquisition.us.fmp import FMPStableClient

            self.fmp_client = FMPStableClient.from_environment()
            self._fmp_environment_checked = True
        return self.fmp_client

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

        yfinance_failed = False
        try:
            frame = self._download_price_history(symbol, start_text, end_text)
        except Exception as exc:
            log.warning("yfinance download failed for %s: %s", symbol, exc)
            yfinance_failed = True
            frame = pd.DataFrame()
        if not frame.empty:
            self.last_source_status[status_key] = "fetched"
            self._write_frame_cache(cache_path, frame)
            return frame

        fmp_cache_path = self._cache_path("fmp", symbol, start_text, end_text)
        fmp_cached = self._read_frame_cache(fmp_cache_path, self.price_ttl_days)
        if fmp_cached is not None:
            self.last_source_status[status_key] = "fmp_cache"
            return fmp_cached

        fmp_client = self._resolve_fmp_client()
        if fmp_client is None:
            self.last_source_status[status_key] = "error" if yfinance_failed else "empty"
            return pd.DataFrame()
        try:
            fallback = fmp_client.price_history_frame(symbol, start_text, end_text)
        except Exception as exc:
            log.warning("FMP price fallback failed for %s: %s", symbol, exc)
            self.last_source_status[status_key] = (
                "error:yfinance_and_fmp" if yfinance_failed else "empty:fmp_error"
            )
            return pd.DataFrame()

        self.last_source_status[status_key] = (
            "fmp_fallback" if not fallback.empty else (
                "error:yfinance_and_fmp_empty" if yfinance_failed else "empty"
            )
        )
        self._write_frame_cache(fmp_cache_path, fallback)
        return fallback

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

    def fetch_india_regime_macro_frame(
        self,
        start: str | date | pd.Timestamp,
        end: str | date | pd.Timestamp,
    ) -> pd.DataFrame:
        """Load a user-supplied official RBI/DBIE export, or fail visibly."""

        status_key = "rbi:policy_rates"
        if self.india_macro_path is None:
            self.last_source_status[status_key] = "unavailable:configure_INVESTMENT_RESEARCH_INDIA_MACRO_PATH"
            return pd.DataFrame()
        if not self.india_macro_path.exists():
            self.last_source_status[status_key] = "error:file_not_found"
            return pd.DataFrame()
        try:
            frame = read_rbi_macro_frame(self.india_macro_path, start, end)
        except Exception as exc:
            log.warning("RBI macro data read failed for %s: %s", self.india_macro_path, exc)
            self.last_source_status[status_key] = f"error:{type(exc).__name__}"
            return pd.DataFrame()
        self.last_source_status[status_key] = "file" if not frame.empty else "empty"
        return frame

    def get_regime_inputs(
        self,
        as_of_date: str | date | pd.Timestamp | None = None,
        *,
        market: str = "US",
        benchmark_symbol: str | None = None,
        vix_symbol: str | None = None,
        include_macro: bool = False,
        lookback_days: int = 520,
        macro_lookback_months: int = 18,
    ) -> RegimeMarketData:
        """Return normalized frames needed by the regime classifier."""

        self.last_source_status = {}
        normalized_market = _normalized_market(market)
        market_config = regime_symbols_for_market(normalized_market)
        resolved_benchmark = benchmark_symbol or market_config["benchmark"]
        resolved_vix = vix_symbol or market_config["volatility"]
        end = _to_timestamp(as_of_date) + pd.Timedelta(days=1) if as_of_date is not None else pd.Timestamp.today().normalize()
        price_start = end - pd.Timedelta(days=lookback_days)
        macro_start = end - pd.DateOffset(months=macro_lookback_months)

        price_frame = self.fetch_price_history(resolved_benchmark, price_start, end)
        vix_frame = self.fetch_price_history(resolved_vix, price_start, end)
        macro_frame = None
        if include_macro:
            if market_config["macro_provider"] == "fred":
                macro_frame = self.fetch_regime_macro_frame(macro_start, end)
            elif market_config["macro_provider"] == "rbi":
                macro_frame = self.fetch_india_regime_macro_frame(macro_start, end)
        self.last_source_status["regime:market"] = normalized_market
        return RegimeMarketData(
            price_frame=price_frame,
            vix_frame=vix_frame,
            macro_frame=macro_frame,
            source_status=dict(self.last_source_status),
            fetched_at=self.now_func().isoformat(),
        )
