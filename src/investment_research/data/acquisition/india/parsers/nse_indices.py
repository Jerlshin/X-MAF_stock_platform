"""Pure parser for NSE's official daily all-index close CSV."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any

import pandas as pd

from investment_research.data.store.base import ensure_utc
from investment_research.data.store.records import IndexBarRecord


PARSER_VERSION = "nse-index-close-v1"
SUPPORTED_INDEX_ALIASES = {
    "NIFTY 50": "NIFTY 50",
    "NIFTY50": "NIFTY 50",
    "NIFTY": "NIFTY 50",
    "INDIA VIX": "INDIA VIX",
    "INDIAVIX": "INDIA VIX",
}


def _key(value: Any) -> str:
    return "".join(ch for ch in str(value or "").strip().upper() if ch.isalnum())


def _columns(frame: pd.DataFrame) -> dict[str, str]:
    return {_key(column): str(column) for column in frame.columns}


def _column(columns: dict[str, str], *aliases: str) -> str | None:
    for alias in aliases:
        found = columns.get(_key(alias))
        if found is not None:
            return found
    return None


def _number(value: Any) -> float | None:
    parsed = pd.to_numeric(str(value).replace(",", "").strip(), errors="coerce")
    return None if pd.isna(parsed) else float(parsed)


def _frame(payload: bytes | str | Path | pd.DataFrame) -> pd.DataFrame:
    if isinstance(payload, pd.DataFrame):
        return payload.copy()
    if isinstance(payload, bytes):
        return pd.read_csv(BytesIO(payload))
    if isinstance(payload, Path):
        return pd.read_csv(payload)
    text = str(payload)
    if "\n" in text or "," in text:
        return pd.read_csv(StringIO(text))
    return pd.read_csv(Path(text))


def parse_nse_index_history(
    payload: bytes | str | Path | pd.DataFrame,
    *,
    fetched_at: datetime,
    raw_payload_id: str | None = None,
) -> tuple[tuple[IndexBarRecord, ...], tuple[str, ...]]:
    frame = _frame(payload)
    columns = _columns(frame)
    name_col = _column(columns, "Index Name", "INDEX_NAME", "Index")
    date_col = _column(columns, "Index Date", "INDEX_DATE", "Date")
    open_col = _column(columns, "Open Index Value", "Open")
    high_col = _column(columns, "High Index Value", "High")
    low_col = _column(columns, "Low Index Value", "Low")
    close_col = _column(columns, "Closing Index Value", "Close")
    if None in (name_col, date_col, open_col, high_col, low_col, close_col):
        return (), ("nse_indices: missing required name/date/OHLC columns",)
    previous_col = _column(columns, "Previous Close", "Prev. Close", "Prev Close")
    volume_col = _column(columns, "Volume", "Shares Traded")
    turnover_col = _column(columns, "Turnover", "Turnover (Rs. Cr)", "Turnover (₹ Cr)")

    records: list[IndexBarRecord] = []
    warnings: list[str] = []
    available = ensure_utc(fetched_at)
    for row_number, row in frame.iterrows():
        raw_name = " ".join(str(row[name_col]).strip().upper().split())
        canonical = SUPPORTED_INDEX_ALIASES.get(raw_name) or SUPPORTED_INDEX_ALIASES.get(_key(raw_name))
        if canonical is None:
            continue
        session = pd.to_datetime(row[date_col], dayfirst=True, errors="coerce")
        values = [_number(row[column]) for column in (open_col, high_col, low_col, close_col)]
        if pd.isna(session) or any(value is None for value in values):
            warnings.append(f"nse_indices[{row_number}]: invalid date or OHLC")
            continue
        open_value, high, low, close = (float(value) for value in values if value is not None)
        if high < max(open_value, low, close) or low > min(open_value, high, close):
            warnings.append(f"nse_indices[{row_number}]: OHLC invariant failed")
            continue
        records.append(IndexBarRecord(
            index_code=canonical,
            session_date=session.date(),
            open=open_value,
            high=high,
            low=low,
            close=close,
            previous_close=_number(row[previous_col]) if previous_col else None,
            volume=_number(row[volume_col]) if volume_col else None,
            turnover=_number(row[turnover_col]) if turnover_col else None,
            source="nse_indices",
            source_record_id=f"{canonical}:{session.date().isoformat()}",
            source_rank=100,
            is_provisional=False,
            fetched_at=available,
            available_at=available,
            raw_payload_id=raw_payload_id,
            parser_version=PARSER_VERSION,
        ))
    if not records:
        warnings.append("nse_indices: no supported NIFTY 50 or INDIA VIX bars")
    return tuple(records), tuple(warnings)


__all__ = ["PARSER_VERSION", "parse_nse_index_history"]
