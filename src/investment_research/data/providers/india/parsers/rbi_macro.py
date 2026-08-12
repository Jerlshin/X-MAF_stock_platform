"""Normalize one official RBI/DBIE wide export into canonical macro series."""

from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO, StringIO
from pathlib import Path
import re
from typing import Any

import pandas as pd

from investment_research.data.store.base import ensure_utc
from investment_research.data.store.records import MacroObservationRecord


PARSER_VERSION = "rbi-dbie-v1"
SERIES_ALIASES = {
    "RBI_POLICY_REPO_RATE": ("repo_rate", "policy_repo_rate", "policy_rate", "repo rate"),
    "INDIA_GSEC_2Y_YIELD": ("two_year_yield", "2y_yield", "india_2y_yield", "gsec_2y_yield", "2 year yield"),
    "INDIA_GSEC_10Y_YIELD": ("ten_year_yield", "10y_yield", "india_10y_yield", "gsec_10y_yield", "10 year yield"),
}


def _key(value: Any) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def _date_value(value: Any) -> pd.Timestamp:
    text = str(value or "").strip()
    # DBIE exports vary between ISO and Indian day-first dates. Passing
    # dayfirst=True for ISO strings silently swaps valid month/day pairs.
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}(?:[ T].*)?", text):
        return pd.to_datetime(text, errors="coerce")
    return pd.to_datetime(text, dayfirst=True, errors="coerce")


def _read(payload: bytes | str | Path | pd.DataFrame, content_type: str = "") -> pd.DataFrame:
    if isinstance(payload, pd.DataFrame):
        return payload.copy()
    if isinstance(payload, Path):
        return pd.read_excel(payload) if payload.suffix.lower() in {".xls", ".xlsx"} else pd.read_csv(payload)
    if isinstance(payload, bytes):
        if payload.startswith(b"PK") or "spreadsheet" in content_type or "excel" in content_type:
            return pd.read_excel(BytesIO(payload))
        return pd.read_csv(BytesIO(payload))
    text = str(payload)
    if "\n" in text or "," in text:
        return pd.read_csv(StringIO(text))
    return _read(Path(text), content_type)


def parse_rbi_macro(
    payload: bytes | str | Path | pd.DataFrame,
    *,
    fetched_at: datetime,
    content_type: str = "",
    raw_payload_id: str | None = None,
) -> tuple[tuple[MacroObservationRecord, ...], tuple[str, ...]]:
    frame = _read(payload, content_type)
    lookup = {_key(column): str(column) for column in frame.columns}
    date_column = next((lookup.get(_key(alias)) for alias in ("date", "observation_date", "effective_date") if lookup.get(_key(alias))), None)
    if date_column is None:
        return (), ("rbi_macro: missing date column",)
    resolved = {
        code: next((lookup.get(_key(alias)) for alias in aliases if lookup.get(_key(alias))), None)
        for code, aliases in SERIES_ALIASES.items()
    }
    if resolved["RBI_POLICY_REPO_RATE"] is None:
        return (), ("rbi_macro: missing policy repo rate column",)

    available = ensure_utc(fetched_at)
    records: list[MacroObservationRecord] = []
    warnings: list[str] = []
    for row_number, row in frame.iterrows():
        observed_date = _date_value(row[date_column])
        if pd.isna(observed_date):
            warnings.append(f"rbi_macro[{row_number}]: invalid date")
            continue
        observed = datetime.combine(observed_date.date(), datetime.min.time(), tzinfo=timezone.utc)
        for code, column in resolved.items():
            if column is None:
                continue
            value = pd.to_numeric(str(row[column]).replace(",", "").replace("%", ""), errors="coerce")
            if pd.isna(value):
                continue
            records.append(MacroObservationRecord(
                series_code=code,
                observed_at=observed,
                value=float(value),
                unit="percent",
                frequency="daily",
                source="rbi_dbie",
                source_record_id=f"{code}:{observed.date().isoformat()}",
                fetched_at=available,
                available_at=available,
                raw_payload_id=raw_payload_id,
                parser_version=PARSER_VERSION,
            ))
    if resolved["INDIA_GSEC_2Y_YIELD"] is None or resolved["INDIA_GSEC_10Y_YIELD"] is None:
        warnings.append("rbi_macro: exact 2Y/10Y curve series incomplete; macro-growth remains UNKNOWN")
    if not records:
        warnings.append("rbi_macro: no usable observations")
    return tuple(records), tuple(warnings)


__all__ = ["PARSER_VERSION", "SERIES_ALIASES", "parse_rbi_macro"]
