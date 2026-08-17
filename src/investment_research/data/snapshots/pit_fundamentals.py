"""Point-in-time normalized fundamental history for cross-market training.

The store deliberately accepts only records with an explicit information-
availability date. Fiscal period end is an economic timestamp, not permission
to use a value in a backtest.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

from investment_research.contracts.market import normalize_ticker_for_market


TICKER_COLUMNS = ("ticker", "symbol", "nse_symbol")
PERIOD_COLUMNS = ("fundamental_period_end", "period_end", "fiscal_period_end", "as_of_date")
AVAILABLE_COLUMNS = ("fundamental_available_at", "available_at", "filing_date", "published_at")


def _first_column(frame: pd.DataFrame, candidates: Iterable[str]) -> str | None:
    lookup = {str(column).strip().lower(): str(column) for column in frame.columns}
    for candidate in candidates:
        if candidate in frame.columns:
            return candidate
        match = lookup.get(candidate.lower())
        if match:
            return match
    return None


def _normalize_ticker(value: Any) -> str:
    """Apply the India symbol convention to a PIT history key.

    The India suffix is applied unconditionally, which is a real constraint on
    this store rather than an oversight: every PIT fundamental history built so
    far is an NSE panel keyed by bare NSE symbols. Spelling it with the shared
    rule makes the assumption visible — a US panel would arrive here with
    suffix-free symbols and be silently rewritten, so a second market needs a
    market column here before it needs anything else.
    """

    ticker = str(value or "").strip().upper()
    if not ticker or ticker == "NAN":
        return ""
    return normalize_ticker_for_market(ticker, "INDIA")


def _read_table(path: str | Path) -> pd.DataFrame:
    resolved = Path(path).expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"PIT fundamental history not found: {resolved}")
    if resolved.suffix.lower() == ".parquet":
        return pd.read_parquet(resolved)
    if resolved.suffix.lower() in {".csv", ".txt"}:
        return pd.read_csv(resolved)
    raise ValueError("PIT fundamental history must be parquet or CSV")


class PITFundamentalStore:
    """Select the newest normalized filing available by a decision date."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        frame: pd.DataFrame | None = None,
    ) -> None:
        if frame is None and path is None:
            self.path = ""
            self.frame = pd.DataFrame()
            return
        self.path = str(Path(path).expanduser().resolve()) if path is not None else "<memory>"
        source = frame.copy() if frame is not None else _read_table(path)  # type: ignore[arg-type]
        self.frame = self._normalize(source)

    @staticmethod
    def _normalize(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return pd.DataFrame()
        ticker_col = _first_column(frame, TICKER_COLUMNS)
        period_col = _first_column(frame, PERIOD_COLUMNS)
        available_col = _first_column(frame, AVAILABLE_COLUMNS)
        missing = [
            name
            for name, column in (
                ("ticker", ticker_col),
                ("fundamental_period_end", period_col),
                ("fundamental_available_at", available_col),
            )
            if column is None
        ]
        if missing:
            raise ValueError(f"PIT fundamental history is missing required columns: {missing}")

        normalized = frame.copy()
        normalized["ticker"] = normalized[ticker_col].map(_normalize_ticker)  # type: ignore[index]
        normalized["fundamental_period_end"] = pd.to_datetime(
            normalized[period_col], errors="coerce"  # type: ignore[index]
        ).dt.normalize()
        normalized["fundamental_available_at"] = pd.to_datetime(
            normalized[available_col], errors="coerce"  # type: ignore[index]
        ).dt.normalize()
        normalized = normalized.dropna(
            subset=["ticker", "fundamental_period_end", "fundamental_available_at"]
        )
        normalized = normalized.loc[normalized["ticker"].ne("")]
        invalid = normalized.loc[
            normalized["fundamental_available_at"].lt(normalized["fundamental_period_end"])
        ]
        if not invalid.empty:
            sample = invalid[["ticker", "fundamental_period_end", "fundamental_available_at"]].head(3)
            raise ValueError(
                "fundamental_available_at cannot precede fundamental_period_end: "
                f"{sample.to_dict(orient='records')}"
            )

        identity = {
            str(ticker_col),
            str(period_col),
            str(available_col),
            "ticker",
            "fundamental_period_end",
            "fundamental_available_at",
            "company_name",
            "market",
            "sector",
            "industry",
            "exchange",
            "country",
            "currency",
            "source_sector",
            "source",
            "source_document_url",
        }
        for column in normalized.columns:
            if column not in identity:
                normalized[column] = pd.to_numeric(normalized[column], errors="coerce")
        return normalized.sort_values(
            ["ticker", "fundamental_available_at", "fundamental_period_end"]
        ).reset_index(drop=True)

    @property
    def available(self) -> bool:
        return not self.frame.empty

    def latest_record(self, ticker: str, decision_date: Any) -> dict[str, Any] | None:
        if self.frame.empty:
            return None
        decision = pd.Timestamp(decision_date).normalize()
        normalized_ticker = _normalize_ticker(ticker)
        eligible = self.frame.loc[
            self.frame["ticker"].eq(normalized_ticker)
            & self.frame["fundamental_available_at"].le(decision)
        ]
        if eligible.empty:
            return None
        row = eligible.sort_values(
            ["fundamental_available_at", "fundamental_period_end"]
        ).iloc[-1]
        result = row.to_dict()
        for key, value in list(result.items()):
            if isinstance(value, (float, np.floating)) and np.isnan(value):
                result[key] = np.nan
        return result

    def coverage(self, tickers: Iterable[str], decision_date: Any) -> dict[str, Any]:
        requested = list(dict.fromkeys(_normalize_ticker(ticker) for ticker in tickers))
        available = [ticker for ticker in requested if self.latest_record(ticker, decision_date)]
        return {
            "decision_date": pd.Timestamp(decision_date).date().isoformat(),
            "requested": len(requested),
            "available": len(available),
            "coverage": (len(available) / len(requested)) if requested else 0.0,
            "missing_tickers": sorted(set(requested) - set(available)),
        }
