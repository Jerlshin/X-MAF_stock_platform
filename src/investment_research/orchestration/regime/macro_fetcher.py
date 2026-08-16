"""Compatibility wrappers for regime macro inputs.

The production cached implementation lives in investment_research.data.acquisition.us.market_data.
"""

from __future__ import annotations

from datetime import date
from typing import Callable

import pandas as pd

from investment_research.data.acquisition.us.market_data import REGIME_FRED_SERIES, download_fred_series, fetch_fred_macro_frame


def fetch_macro_frame(
    start: str | date | pd.Timestamp,
    end: str | date | pd.Timestamp,
    *,
    read_csv: Callable[..., pd.DataFrame] = pd.read_csv,
) -> pd.DataFrame:
    """Fetch DGS10, DGS2, and FEDFUNDS and expose derived regime macro columns."""

    return fetch_fred_macro_frame(start, end, read_csv=read_csv)
