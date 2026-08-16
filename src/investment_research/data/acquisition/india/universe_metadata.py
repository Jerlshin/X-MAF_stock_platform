"""Fetch the NSE constituent list that defines the India universe.

Network I/O over a public NSE archive CSV, which is why it lives in
acquisition. NSE rejects requests without a browser-ish User-Agent, so the
fetch sets one explicitly rather than failing mysteriously.

`_dedupe_tickers` deliberately preserves first-seen order: the constituent list
is ranked, so sorting or set-deduplicating it would silently change which
symbols survive a `target_size` cap.

It was declared inside the dataset builder, so building the company-alias
corpus — an operator task with nothing to do with training — imported the
training stack.
"""

from __future__ import annotations

import io
import logging
import urllib.request

import pandas as pd

from investment_research.data.reference.india_sectors import canonicalize_india_sector
from investment_research.data.reference.universes import IN_TICKERS

log = logging.getLogger(__name__)

#: Default India universe size when a caller does not cap it.
DEFAULT_IN_UNIVERSE_SIZE = 500


def _dedupe_tickers(tickers: list) -> list:
    """Keep ticker order stable while removing accidental duplicates.

    Order matters: the constituent list is ranked, so sorting or set-based
    deduplication would silently change which symbols survive a size cap.
    """
    return list(dict.fromkeys(tickers))


NSE_NIFTY500_CONSTITUENTS_URL = "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"


def _nse_symbol_to_yfinance(symbol: str) -> str:
    """Convert an NSE constituent symbol into the yfinance NSE ticker form."""
    clean = str(symbol or "").strip().upper()
    if not clean:
        return ""
    if clean.endswith(".NS"):
        return clean
    return f"{clean}.NS"


def _normalize_metadata_text(value) -> str:
    if value is None or pd.isna(value):
        return ""
    return str(value).strip()


def _metadata_from_nse_row(row: pd.Series, index_name: str) -> dict:
    """Build project metadata from an NSE index constituent CSV row."""
    lower_cols = {str(col).strip().lower(): col for col in row.index}
    symbol_col = lower_cols.get("symbol")
    if not symbol_col:
        return {}

    symbol = _normalize_metadata_text(row.get(symbol_col)).upper()
    ticker = _nse_symbol_to_yfinance(symbol)
    if not ticker:
        return {}

    sector_col = (
        lower_cols.get("sector")
        or lower_cols.get("macro-economic sector")
        or lower_cols.get("macro economic sector")
        or lower_cols.get("industry")
        or lower_cols.get("basic industry")
    )
    industry_col = lower_cols.get("industry") or lower_cols.get("basic industry")
    company_col = lower_cols.get("company name") or lower_cols.get("company")
    isin_col = lower_cols.get("isin code") or lower_cols.get("isin")
    series_col = lower_cols.get("series")

    source_sector = _normalize_metadata_text(row.get(sector_col)) if sector_col else ""
    industry = _normalize_metadata_text(row.get(industry_col)) if industry_col else source_sector
    canonical_sector = canonicalize_india_sector(source_sector or industry)

    return {
        "ticker": ticker,
        "nse_symbol": symbol,
        "company_name": _normalize_metadata_text(row.get(company_col)) if company_col else "",
        "isin": _normalize_metadata_text(row.get(isin_col)) if isin_col else "",
        "series": _normalize_metadata_text(row.get(series_col)) if series_col else "",
        "industry": industry,
        "source_sector": source_sector,
        "sector": canonical_sector,
        "index_membership": index_name,
        "exchange": "NSE",
        "country": "India",
        "currency": "INR",
    }


def _read_csv_with_user_agent(url: str) -> pd.DataFrame:
    """Read an NSE CSV URL with browser-like headers for Colab compatibility."""
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "text/csv,application/csv,text/plain,*/*",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = response.read()
    from io import BytesIO

    return pd.read_csv(BytesIO(payload))


def load_india_universe_metadata(
    universe_csv: str | None = None,
    universe_url: str | None = None,
    target_size: int = DEFAULT_IN_UNIVERSE_SIZE,
    index_name: str = "NIFTY 500",
) -> tuple[list[str], dict[str, dict]]:
    """
    Load the India stock universe and metadata.

    Preferred source is an NSE-style constituent CSV with a Symbol column. In
    Colab, the default URL targets the public Nifty 500 constituent file. If
    the source is unavailable, we fall back to the small bundled India universe
    so local smoke tests still run deterministically.
    """
    source = universe_csv or universe_url or NSE_NIFTY500_CONSTITUENTS_URL
    frame = pd.DataFrame()
    try:
        if universe_csv:
            frame = pd.read_csv(universe_csv)
        else:
            frame = _read_csv_with_user_agent(source)
    except Exception as exc:
        log.warning(
            "Could not load India universe from %s: %s. Falling back to bundled %d tickers.",
            source,
            exc,
            len(IN_TICKERS),
        )

    metadata: dict[str, dict] = {}
    tickers: list[str] = []
    if not frame.empty:
        for _, row in frame.iterrows():
            item = _metadata_from_nse_row(row, index_name=index_name)
            ticker = item.get("ticker")
            if ticker and ticker not in metadata:
                metadata[ticker] = item
                tickers.append(ticker)
            if target_size and len(tickers) >= target_size:
                break

    if not tickers:
        tickers = _dedupe_tickers(IN_TICKERS)
        metadata = {
            ticker: {
                "ticker": ticker,
                "nse_symbol": ticker.replace(".NS", ""),
                "company_name": "",
                "isin": "",
                "series": "",
                "industry": "",
                "source_sector": "",
                "sector": "Unknown",
                "index_membership": "Bundled India Starter Universe",
                "exchange": "NSE",
                "country": "India",
                "currency": "INR",
            }
            for ticker in tickers
        }

    return tickers, metadata

