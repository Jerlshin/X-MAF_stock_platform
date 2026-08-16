"""Isolated lower-precedence yfinance gap fill for NSE daily bars."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import pandas as pd

from investment_research.data.store.base import utc_now
from investment_research.data.store.records import PriceBarRecord


YFINANCE_OHLC_RANK = 10


def fetch_yfinance_gap_bars(
    symbols: Iterable[str],
    *,
    start: date,
    end: date,
    downloader: Callable[..., Any] | None = None,
) -> list[PriceBarRecord]:
    """Fetch daily candles without allowing them to outrank exchange bars."""

    if end < start:
        raise ValueError("end must be on or after start")
    if downloader is None:
        import yfinance as yf  # lazy optional network path

        downloader = yf.download
    fetched_at = utc_now()
    records: list[PriceBarRecord] = []
    for raw_symbol in symbols:
        symbol = raw_symbol.strip().upper().removesuffix(".NS")
        ticker = f"{symbol}.NS"
        frame = downloader(
            ticker, start=start.isoformat(), end=(end + timedelta(days=1)).isoformat(),
            interval="1d", auto_adjust=False, progress=False,
        )
        if frame is None or getattr(frame, "empty", True):
            continue
        if isinstance(frame.columns, pd.MultiIndex):
            if ticker in frame.columns.get_level_values(-1):
                frame = frame.xs(ticker, axis=1, level=-1)
            elif len(frame.columns.get_level_values(-1).unique()) == 1:
                frame = frame.droplevel(-1, axis=1)
        columns = {str(column).strip().lower().replace(" ", ""): column for column in frame.columns}
        for observed, row in frame.iterrows():
            values = {
                name: pd.to_numeric(row[columns[name]], errors="coerce") if name in columns else None
                for name in ("open", "high", "low", "close", "volume")
            }
            if any(pd.isna(values[name]) for name in ("open", "high", "low", "close")):
                continue
            session_date = pd.Timestamp(observed).date()
            records.append(PriceBarRecord(
                symbol=symbol, interval="1d",
                bar_at=datetime.combine(session_date, time.min, tzinfo=timezone.utc),
                open=float(values["open"]), high=float(values["high"]), low=float(values["low"]), close=float(values["close"]),
                volume=float(values["volume"]) if values["volume"] is not None and not pd.isna(values["volume"]) else None,
                source="yfinance_gap_fill", fetched_at=fetched_at, available_at=fetched_at,
                ohlc_source_rank=YFINANCE_OHLC_RANK, volume_source_rank=YFINANCE_OHLC_RANK,
                quality_flags=("SECONDARY_GAP_FILL",),
            ))
    return records


__all__ = ["YFINANCE_OHLC_RANK", "fetch_yfinance_gap_bars"]
