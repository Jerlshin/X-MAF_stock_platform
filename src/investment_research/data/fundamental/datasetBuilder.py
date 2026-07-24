"""
=============================================================================
LambdaMART Training Dataset Builder
AI Stock Research Platform — Fundamental Agent
=============================================================================

PURPOSE
-------
Build a point-in-time training dataset for XGBoost LambdaMART ranking model.
Each row represents one stock at one rebalance date, with:
  - Fundamental features computed from data available ON or BEFORE that date
  - Forward return labels computed AFTER that date (6M and 12M excess returns)
  - query_id = rebalance_date (for LambdaMART grouping)

POINT-IN-TIME CORRECTNESS
--------------------------
This is the most critical design constraint. We NEVER use data that was not
publicly available on the rebalance date. We enforce this by:
  1. Using the SEC filing date (not the fiscal period end date) as the
     "data availability" date for all fundamental metrics.
  2. Adding a 5-day buffer after filing date before using any data, to
     account for market dissemination lag.
  3. Return labels are computed starting from the rebalance date (not
     filing date), so there is no future data leakage.

DATA SOURCES (FREE / OPEN-SOURCE)
-----------------------------------
US Market:
  - SEC EDGAR XBRL: https://www.sec.gov/cgi-bin/browse-edgar
    (quarterly zip files, free, available since 2009)
  - secfsdstools: pip install secfsdstools  (EDGAR wrapper library)
  - yfinance: adjusted price history for return labels and sector ETF benchmarks

India Market:
  - yfinance: NSE/BSE tickers available (limited fundamental history)
  - Note: India section uses yfinance fundamentals as a fallback.
    For production, replace with NSE bulk data or vendor API.

DATASET SHAPE
-------------
Each row:
  rebalance_date | ticker | market | sector | gics_code |
  [16 fundamental features] |
  label_6m_excess | label_12m_excess | label_outperform_12m | label_drawdown_bucket |
  query_id

LAMBDAMART GROUPING
-------------------
query_id = rebalance_date          (recommended for prototype)
query_id = rebalance_date_market   (recommended for multi-market)

USAGE
-----
  python build_lambdamart_dataset.py --market US
  python build_lambdamart_dataset.py --market US --lookback-years 15
  python build_lambdamart_dataset.py --market IN --start 2018-01-01 --end 2023-12-31
  python build_lambdamart_dataset.py --market ALL --lookback-years 15

OUTPUT
------
  lambdamart_dataset_US.parquet
  lambdamart_dataset_IN.parquet
  lambdamart_dataset_ALL.parquet
  dataset_build_report.json     (statistics, coverage, missing data summary)

=============================================================================
"""

import os
import json
import logging
import argparse
import warnings
import sqlite3
import re
import sys
import shutil
import gc
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Optional

import numpy as np
import pandas as pd
import yfinance as yf

from investment_research.paths import (
    CACHE_ROOT,
    INDIA_DATASETS_ROOT,
    US_DATASETS_ROOT,
    WORKTREE_ROOT,
)

if __package__ in (None, ""):
    REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if REPO_ROOT not in sys.path:
        sys.path.insert(0, REPO_ROOT)

from investment_research.data.fundamental.sector_fallbacks import resolve_us_sector
from investment_research.data.fundamental.factor_definitions import derive_statement_factors
from investment_research.data.fundamental.ticker_maintenance import normalize_us_ticker_universe
from investment_research.data.fundamental.india_bhavcopy_stores import (
    BenchmarkStore,
    BhavcopyPriceStore,
    CorporateActionStore,
    PITMembershipStore,
    compute_price_feature_snapshot,
)
from investment_research.data.fundamental.pit_fundamentals import PITFundamentalStore
from investment_research.data.ownership.model_features import build_ownership_model_features
from investment_research.data.ownership.store import OwnershipStore

warnings.filterwarnings("ignore")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


def quiet_yfinance_logs() -> None:
    """Suppress noisy yfinance crumb/auth HTTP logs during large provider runs."""
    for logger_name in ("yfinance", "yfinance.scrapers", "yfinance.data"):
        yf_logger = logging.getLogger(logger_name)
        yf_logger.setLevel(logging.CRITICAL)
        yf_logger.propagate = False


# =============================================================================
# CONFIGURATION
# =============================================================================

# US: rebalance quarterly on these months
US_REBALANCE_MONTHS = [3, 6, 9, 12]

# India: rebalance semi-annually (Q2 results lag + annual reports)
IN_REBALANCE_MONTHS = [6, 12]

# Days after filing date before we consider data "safe to use"
FILING_LAG_DAYS = 5

# Forward return windows (trading days)
FORWARD_6M_DAYS = 126   # ~6 calendar months
FORWARD_12M_DAYS = 252  # ~12 calendar months

# Minimum data points required to compute a valid ratio
MIN_HISTORY_QUARTERS = 3

# Default training sample size controls
MIN_TICKER_UNIVERSE_SIZE = 200
DEFAULT_LOOKBACK_YEARS = 15
DEFAULT_IN_LOOKBACK_YEARS = 20
DEFAULT_IN_UNIVERSE_SIZE = 500
DEFAULT_WORKERS = max(1, min(8, (os.cpu_count() or 2)))
MIN_SECTOR_RELATIVE_PEERS = 5
CHECKPOINT_DIRNAME = "_dataset_checkpoints"
INDIA_REBALANCE_MODE_MONTHS = {
    "month_end": list(range(1, 13)),
    "quarter_end": [3, 6, 9, 12],
    "semiannual": IN_REBALANCE_MONTHS,
}

RAW_FACTOR_FEATURES = [
    "market_cap",
    "roe",
    "roa",
    "roic",
    "operating_margin",
    "gross_margin",
    "fcf_conversion",
    "ocf_ebitda",
    "revenue_cagr",
    "revenue_accel",
    "eps_growth",
    "fcf_growth",
    "debt_to_equity",
    "current_ratio",
    "net_debt_ebitda",
    "interest_coverage",
    "pe_ratio",
    "pb_ratio",
    "ev_ebitda",
    "price_to_fcf",
    "peg_ratio",
    "alpha_quality_growth",
    "alpha_earnings_quality",
    "alpha_efficient_growth",
    "alpha_value_quality",
    "alpha_balance_sheet",
    "alpha_fcf_momentum",
    "alpha_roic_spread",
    "alpha_margin_quality",
    "total_asset_growth",
    "capex_intensity",
    "accruals",
    "shares_outstanding_change",
    "dividend_yield",
    "buyback_yield",
    "piotroski_f_score",
    "altman_z",
]

# The India LambdaMART artifact was trained on price/technical features plus
# their point-in-time sector ranks. Keep these in the same shared ranking
# helper used by historical builds and live inference.
INDIA_PRICE_SECTOR_FEATURES = [
    "price_momentum_1m",
    "price_momentum_3m",
    "price_momentum_6m",
    "price_momentum_9m",
    "price_momentum_12m",
    "price_volatility_1m",
    "price_volatility_3m",
    "price_volatility_6m",
    "price_volatility_12m",
    "price_drawdown_6m",
    "price_drawdown_12m",
    "price_to_50dma",
    "price_to_200dma",
    "price_52w_high_gap",
    "price_52w_low_gap",
    "avg_volume_3m",
    "volume_trend_1m_12m",
]

LOWER_IS_BETTER_SECTOR_FEATURES = {
    "debt_to_equity",
    "net_debt_ebitda",
    "pe_ratio",
    "pb_ratio",
    "ev_ebitda",
    "price_to_fcf",
    "peg_ratio",
    "total_asset_growth",
    "capex_intensity",
    "accruals",
    "shares_outstanding_change",
}

REGIME_FRED_SERIES = {
    "DGS10": "dgs10",
    "DGS2": "dgs2",
    "FEDFUNDS": "fed_funds",
}

# Sector ETF benchmarks for excess return calculation (US)
US_SECTOR_ETFS = {
    "Technology":             "XLK",
    "Health Care":            "XLV",
    "Financials":             "XLF",
    "Consumer Discretionary": "XLY",
    "Consumer Staples":       "XLP",
    "Industrials":            "XLI",
    "Energy":                 "XLE",
    "Materials":              "XLB",
    "Real Estate":            "XLRE",
    "Communication Services": "XLC",
    "Utilities":              "XLU",
    "Unknown":                "SPY",   # fallback
}

# India sector proxy ETFs (Nifty sector indices via NSE)
IN_SECTOR_ETFS = {
    "Information Technology": "^CNXIT",
    "Banks":                  "^NSEBANK",
    "Pharmaceuticals":        "^CNXPHARMA",
    "Automobiles":            "^CNXAUTO",
    "Energy":                 "^CNXENERGY",
    "FMCG":                   "^CNXFMCG",
    "Metals":                 "^CNXMETAL",
    "Realty":                 "^CNXREALTY",
    # Broader NSE macro-industry sectors (no dedicated proxy ETF -> Nifty 50 fallback).
    "Capital Goods":          "^NSEI",
    "Construction":           "^NSEI",
    "Consumer Durables":      "^NSEI",
    "Services":               "^NSEI",
    "Telecom":                "^NSEI",
    "Media":                  "^NSEI",
    "Textiles":               "^NSEI",
    "Chemicals":              "^NSEI",
    "Diversified":            "^NSEI",
    "Unknown":                "^NSEI",  # Nifty 50 fallback
}

INDIA_SECTOR_ALIASES = {
    "technology": "Information Technology",
    "information technology": "Information Technology",
    "software": "Information Technology",
    "it": "Information Technology",
    "financial services": "Banks",
    "financial service": "Banks",
    "finance": "Banks",
    "nbfc": "Banks",
    "banks": "Banks",
    "banking": "Banks",
    "bank": "Banks",
    "healthcare": "Pharmaceuticals",
    "health care": "Pharmaceuticals",
    "healthcare services": "Pharmaceuticals",
    "healthcare equipment": "Pharmaceuticals",
    "pharmaceuticals": "Pharmaceuticals",
    "pharma": "Pharmaceuticals",
    "consumer defensive": "FMCG",
    "consumer staples": "FMCG",
    "fast moving consumer goods": "FMCG",
    "consumer goods": "FMCG",
    "food products": "FMCG",
    "beverages": "FMCG",
    "fmcg": "FMCG",
    "consumer cyclical": "Automobiles",
    "consumer discretionary": "Automobiles",
    "automobiles": "Automobiles",
    "automobile and auto components": "Automobiles",
    "auto components": "Automobiles",
    "auto": "Automobiles",
    "energy": "Energy",
    "oil gas & consumable fuels": "Energy",
    "oil gas and consumable fuels": "Energy",
    "power": "Energy",
    "utilities": "Energy",
    "basic materials": "Metals",
    "materials": "Metals",
    "metals & mining": "Metals",
    "metals and mining": "Metals",
    "mining": "Metals",
    "cement": "Metals",
    "cement & cement products": "Metals",
    "chemicals": "Metals",
    "construction materials": "Metals",
    "metals": "Metals",
    "real estate": "Realty",
    "realty": "Realty",
    "construction": "Construction",
    "construction & engineering": "Construction",
    "capital goods": "Capital Goods",
    "industrials": "Capital Goods",
    "industrial manufacturing": "Capital Goods",
    "consumer durables": "Consumer Durables",
    "services": "Services",
    "consumer services": "Services",
    "telecommunication": "Telecom",
    "telecom": "Telecom",
    "media entertainment & publication": "Media",
    "media entertainment and publication": "Media",
    "media": "Media",
    "textiles": "Textiles",
    "chemicals": "Chemicals",
    "diversified": "Diversified",
}

ALPHA_VANTAGE_ENV_VAR = "ALPHAVANTAGE_API_KEY"
ALPHA_VANTAGE_ENV_VARS = ("ALPHAVANTAGE_API_KEY", "ALPHA_VANTAGE_API_KEY")
ALPHA_VANTAGE_BASE_URL = "https://www.alphavantage.co/query"
ALPHA_VANTAGE_DEFAULT_CACHE_DIR = str(CACHE_ROOT / "alpha_vantage")
ALPHA_VANTAGE_DEFAULT_REQUESTS_PER_MINUTE = 75
ALPHA_VANTAGE_RESOLVED_SYMBOLS_FILE = "resolved_symbols.json"
NSE_NIFTY500_CONSTITUENTS_URL = "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"

# Alpha Vantage global symbols vary by exchange. Use an explicit map whenever
# possible; these defaults cover the common India path while allowing overrides.
ALPHA_VANTAGE_DEFAULT_SYMBOL_ALIASES = {
    "^NSEI": "NIFTY50.INDX",
    "^NSEBANK": "NIFTYBANK.INDX",
    "^CNXIT": "NIFTY50.INDX",
    "^CNXPHARMA": "NIFTY50.INDX",
    "^CNXAUTO": "NIFTY50.INDX",
    "^CNXENERGY": "NIFTY50.INDX",
    "^CNXFMCG": "NIFTY50.INDX",
    "^CNXMETAL": "NIFTY50.INDX",
    "^CNXREALTY": "NIFTY50.INDX",
}

# Universe definition
US_TICKERS = [
    # Large-cap US stocks (broad S&P 500 representative sample)
    "AAPL", "MSFT", "GOOGL", "AMZN", "META", "NVDA", "TSLA", "BRK-B",
    "JPM", "JNJ", "V", "PG", "HD", "MA", "UNH", "DIS", "ADBE",
    "NFLX", "CMCSA", "PEP", "KO", "INTC", "CSCO", "VZ", "ABT", "PFE",
    "MRK", "T", "XOM", "CVX", "WMT", "CRM", "ACN", "AVGO", "TXN",
    "QCOM", "HON", "PM", "LLY", "COST", "MCD", "NEE", "DHR", "BMY",
    "AMGN", "IBM", "ORCL", "CAT", "GS", "MS", "BAC", "WFC", "C",
    "GE", "MMM", "RTX", "BA", "UPS", "FDX", "SHW", "ECL", "APD",
    "GOOG", "ABBV", "LIN", "TMO", "ISRG", "INTU",
    "AMD", "BKNG", "SPGI", "AXON", "LOW", "PGR", "BLK", "UNP",
    "SYK", "TJX", "ETN", "GILD", "DE", "BSX", "ADP", "MDLZ",
    "SCHW", "COP", "CB", "MRSH", "ADI", "VRTX", "LRCX", "AMT",
    "KLAC", "MU", "BX", "SBUX", "CME", "SO",
    "NKE", "MO", "ICE", "DUK", "FISV", "ELV", "WM", "CI", "MCO",
    "CDNS", "SNPS", "APH", "EQIX", "TT", "PH", "MCK", "CMG",
    "AON", "TDG", "REGN", "WELL", "CL", "USB", "ZTS",
    "PNC", "MSI", "ITW", "HCA", "AJG", "ORLY", "EMR", "EOG",
    "MAR", "APO", "COF", "BK", "RCL", "NOC", "GD",
    "ADSK", "CTAS", "WMB", "TRV", "AZO", "ROP",
    "CSX", "JCI", "AEP", "COR", "TFC", "FTNT", "AFL", "FCX",
    "NSC", "OKE", "DLR", "PAYX", "ALL", "PSA",
    "MET", "PCAR", "O", "GWW", "AMP", "KMI", "ROST", "D",
    "SPG", "URI", "FICO", "MNST", "MPC", "CMI", "DHI", "LHX",
    "PSX", "NEM", "AIG", "F", "VLO", "KR", "A",
    "KMB", "EXC", "LEN", "CCI", "TEL", "FAST", "MSCI",
    "FIS", "PEG", "AME", "EA", "YUM", "PRU", "HUM",
    "IDXX", "TRGP", "SRE", "CTSH", "VRSK",
    "ODFL", "CHTR", "XEL", "GLW", "IQV", "IR", "GIS", "RSG",
    "PCG", "ACGL", "ED", "MLM", "GEV", "VMC", "EFX", "CBRE",
    "WAB", "IT", "EXR", "NUE", "HIG", "EIX", "XYL", "DD",
    "DAL", "MTD", "HPQ", "AVB", "WTW", "GRMN", "LULU", "ROK",
    "EBAY", "TSCO", "BRO", "CSGP", "CAH", "PPG", "MPWR",
    "IRM", "ON", "AWK", "GPN", "TROW",
    "FITB", "DOV", "DTE", "STT", "BR", "EQR",
    "PPL", "LYB", "TYL", "MTB", "WEC", "NTAP", "CHD", "ROL",
    "SBAC", "IFF", "STE", "ES", "WST", "HBAN", "PHM",
    "WY", "NTRS", "AEE", "FE", "INVH", "CBOE", "RF", "TER",
    "WDC", "PTC", "LDOS", "LUV", "CINF", "ATO", "STX", "PODD",
    "EXPE", "CMS", "TDY", "PKG", "ZBH", "DRI", "CLX", "UAL",
    "LH", "MKC", "BBY", "HOLX", "COO", "OMC", "BALL",
    "J", "TXT", "SWKS", "MOH", "NRG", "BAX", "IEX", "MAS",
    "ARE", "DGX", "ESS", "MAA", "EXPD", "DG", "NVR",
]

# Fallback CIK hints for the prototype US universe. When yfinance metadata is
# unavailable, we can still resolve the common sample tickers against the local
# SEC index and keep the pipeline point-in-time correct.
US_TICKER_CIK_FALLBACK = {
    "AAPL": 320193,
    "MSFT": 789019,
    "GOOGL": 1652044,
    "AMZN": 1018724,
    "META": 1326801,
    "NVDA": 1045810,
    "TSLA": 1318605,
    "BRK-B": 1067983,
    "JPM": 19617,
    "JNJ": 200406,
    "V": 1403161,
    "PG": 80424,
    "HD": 354950,
    "MA": 1141391,
    "UNH": 731766,
    "DIS": 1744489,
    "NFLX": 1065280,
    "CMCSA": 1166691,
    "PEP": 77476,
    "KO": 21344,
    "INTC": 50863,
    "CSCO": 858877,
    "VZ": 732712,
    "ABT": 1800,
    "PFE": 78003,
    "MRK": 310158,
    "T": 732717,
    "XOM": 34088,
    "CVX": 93410,
    "WMT": 104169,
    "CRM": 1108524,
    "ACN": 1467373,
    "AVGO": 1730168,
    "TXN": 97476,
    "QCOM": 804328,
    "HON": 773840,
    "PM": 1413329,
    "LLY": 59478,
    "COST": 909832,
    "MCD": 63908,
    "NEE": 753308,
    "DHR": 313616,
    "BMY": 14272,
    "AMGN": 318154,
    "IBM": 51143,
    "ORCL": 1341439,
    "CAT": 18230,
    "GS": 886982,
    "MS": 895421,
    "BAC": 70858,
    "WFC": 72971,
    "C": 831001,
    "GE": 40545,
    "MMM": 66740,
    "RTX": 101829,
    "BA": 12927,
    "UPS": 1090727,
    "FDX": 1048911,
    "SHW": 89800,
    "ECL": 31462,
    "APD": 2969,
    "FISV": 798354,
    "MRSH": 62709,
}

IN_TICKERS = [
    # Nifty 50 representative sample (NSE suffix)
    "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "HINDUNILVR.NS",
    "ICICIBANK.NS", "KOTAKBANK.NS", "SBIN.NS", "BHARTIARTL.NS", "ITC.NS",
    "ASIANPAINT.NS", "AXISBANK.NS", "LT.NS", "BAJFINANCE.NS", "HCLTECH.NS",
    "TITAN.NS", "WIPRO.NS", "ULTRACEMCO.NS", "NESTLEIND.NS", "SUNPHARMA.NS",
    "ONGC.NS", "POWERGRID.NS", "NTPC.NS", "COALINDIA.NS", "TATASTEEL.NS",
    "INDUSINDBK.NS", "TECHM.NS", "BAJAJFINSV.NS", "DIVISLAB.NS", "DRREDDY.NS",
    "CIPLA.NS", "EICHERMOT.NS", "HEROMOTOCO.NS", "TATAMOTORS.NS", "M&M.NS",
    "MARUTI.NS", "JSWSTEEL.NS", "GRASIM.NS", "ADANIPORTS.NS", "APOLLOHOSP.NS",
]


def canonicalize_india_sector(sector: Optional[str]) -> str:
    """Map provider sector labels into the India benchmark-sector keys."""
    if sector in (None, ""):
        return "Unknown"
    text = str(sector).strip()
    if text in IN_SECTOR_ETFS:
        return text
    # normalize punctuation/whitespace so labels like "Oil, Gas & Consumable Fuels"
    # match the alias "oil gas & consumable fuels".
    lowered = " ".join(text.lower().replace(",", " ").replace("/", " ").split())
    if lowered in INDIA_SECTOR_ALIASES:
        return INDIA_SECTOR_ALIASES[lowered]
    for alias, canonical in INDIA_SECTOR_ALIASES.items():
        if alias and alias in lowered:
            return canonical
    return "Unknown"


def resolve_market_sector(market: str, ticker: str, sector: Optional[str]) -> str:
    """Resolve provider sector metadata using market-specific canonical labels."""
    market_key = str(market or "US").upper()
    if market_key == "US":
        return resolve_us_sector(ticker, sector)
    if market_key in {"IN", "INDIA"}:
        return canonicalize_india_sector(sector)
    return str(sector or "Unknown").strip() or "Unknown"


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


def _load_alpha_vantage_symbol_map(path: str | None) -> dict[str, str]:
    """Load optional Alpha Vantage symbol aliases from JSON or two-column CSV."""
    mapping = dict(ALPHA_VANTAGE_DEFAULT_SYMBOL_ALIASES)
    if not path:
        return mapping

    map_path = os.path.abspath(path)
    if not os.path.exists(map_path):
        raise FileNotFoundError(f"Alpha Vantage symbol map not found: {map_path}")

    if map_path.endswith(".json"):
        with open(map_path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        if not isinstance(payload, dict):
            raise ValueError("Alpha Vantage JSON symbol map must be an object.")
        mapping.update({str(k): str(v) for k, v in payload.items()})
        return mapping

    frame = pd.read_csv(map_path)
    lower_cols = {str(col).lower(): col for col in frame.columns}
    source_col = lower_cols.get("ticker") or lower_cols.get("source") or frame.columns[0]
    target_col = lower_cols.get("alpha_vantage_symbol") or lower_cols.get("symbol") or frame.columns[1]
    for _, row in frame.iterrows():
        source = str(row[source_col]).strip()
        target = str(row[target_col]).strip()
        if source and target and source.lower() != "nan" and target.lower() != "nan":
            mapping[source] = target
    return mapping


class AlphaVantageClient:
    """Small cached Alpha Vantage client for prices and fundamentals."""

    def __init__(
        self,
        api_key: str | None,
        cache_dir: str = ALPHA_VANTAGE_DEFAULT_CACHE_DIR,
        symbol_map: Optional[dict[str, str]] = None,
        max_requests_per_minute: int | None = ALPHA_VANTAGE_DEFAULT_REQUESTS_PER_MINUTE,
        auto_resolve_symbols: bool = True,
    ):
        if not api_key:
            raise ValueError(
                f"Alpha Vantage API key is required. Pass --alpha-vantage-api-key "
                f"or set one of {', '.join(ALPHA_VANTAGE_ENV_VARS)}."
            )
        self.api_key = api_key
        self.cache_dir = os.path.abspath(cache_dir)
        self.symbol_map = {**ALPHA_VANTAGE_DEFAULT_SYMBOL_ALIASES, **(symbol_map or {})}
        self.max_requests_per_minute = max_requests_per_minute
        self.auto_resolve_symbols = auto_resolve_symbols
        self._request_lock = threading.Lock()
        self._symbol_lock = threading.Lock()
        self._request_timestamps: list[float] = []
        os.makedirs(self.cache_dir, exist_ok=True)
        self._resolved_symbols_path = os.path.join(self.cache_dir, ALPHA_VANTAGE_RESOLVED_SYMBOLS_FILE)
        self._resolved_symbols = self._load_resolved_symbols()

    def resolve_symbol(self, ticker: str) -> str:
        """Return the provider symbol for a project ticker."""
        if ticker in self.symbol_map:
            return self.symbol_map[ticker]
        base = str(ticker).strip()
        with self._symbol_lock:
            if base in self._resolved_symbols:
                return self._resolved_symbols[base]
        if base.endswith(".NS"):
            root = base[:-3]
            if self.auto_resolve_symbols:
                discovered = self.discover_symbol(base)
                if discovered:
                    return discovered
            return self.symbol_map.get(base, self.symbol_map.get(root, f"{root}.BSE"))
        return base

    def _load_resolved_symbols(self) -> dict[str, str]:
        if not os.path.exists(self._resolved_symbols_path):
            return {}
        try:
            with open(self._resolved_symbols_path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(payload, dict):
            return {}
        return {str(k): str(v) for k, v in payload.items() if v}

    def _save_resolved_symbols(self) -> None:
        tmp_path = f"{self._resolved_symbols_path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(self._resolved_symbols, fh, indent=2, sort_keys=True)
        os.replace(tmp_path, self._resolved_symbols_path)

    def _cache_file_for_key(self, prefix: str, key: str, suffix: str = "json") -> str:
        safe_key = re.sub(r"[^A-Za-z0-9_.-]+", "_", key).strip("_") or "key"
        return os.path.join(self.cache_dir, f"{prefix}_{safe_key}.{suffix}")

    def _cache_path(self, function: str, symbol: str, suffix: str) -> str:
        safe_symbol = re.sub(r"[^A-Za-z0-9_.-]+", "_", symbol).strip("_") or "symbol"
        return os.path.join(self.cache_dir, f"{function}_{safe_symbol}.{suffix}")

    def _fetch_symbol_search(self, keyword: str) -> dict:
        cache_path = self._cache_file_for_key("SYMBOL_SEARCH", keyword, "json")
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as fh:
                    return json.load(fh)
            except (OSError, json.JSONDecodeError):
                pass

        query = {
            "function": "SYMBOL_SEARCH",
            "keywords": keyword,
            "apikey": self.api_key,
        }
        url = f"{ALPHA_VANTAGE_BASE_URL}?{urllib.parse.urlencode(query)}"
        self._throttle_if_needed()
        with urllib.request.urlopen(url, timeout=45) as response:
            payload = json.loads(response.read().decode("utf-8"))
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _alpha_vantage_message(payload: dict) -> Optional[str]:
        """Return Alpha Vantage service/rate-limit/error messages when present."""
        if not isinstance(payload, dict):
            return None
        for key in ("Note", "Information", "Error Message"):
            value = payload.get(key)
            if value:
                return str(value)
        return None

    @staticmethod
    def _score_symbol_match(project_ticker: str, match: dict, company_name: str = "") -> float:
        """Score Alpha Vantage SYMBOL_SEARCH matches for India equities."""
        root = str(project_ticker).replace(".NS", "").upper()
        symbol = str(match.get("1. symbol", "")).upper()
        name = str(match.get("2. name", "")).upper()
        region = str(match.get("4. region", "")).upper()
        currency = str(match.get("8. currency", "")).upper()
        match_type = str(match.get("3. type", "")).upper()
        company_tokens = [
            token for token in re.findall(r"[A-Z0-9]+", str(company_name).upper())
            if len(token) >= 4 and token not in {"LTD", "LIMITED", "INDIA", "PRIVATE"}
        ]

        score = 0.0
        symbol_root = symbol.split(".")[0]
        if symbol_root == root:
            score += 100.0
        elif symbol_root.startswith(root) or root.startswith(symbol_root):
            score += 35.0
        if root in name:
            score += 20.0
        if "INDIA" in region:
            score += 40.0
        if currency == "INR":
            score += 35.0
        if match_type == "EQUITY":
            score += 10.0
        if symbol.endswith((".BSE", ".BOM", ".NSE")):
            score += 25.0
        if company_tokens:
            token_hits = sum(1 for token in company_tokens[:5] if token in name)
            score += min(token_hits * 8.0, 24.0)
        if currency == "USD" and "INDIA" not in region:
            score -= 20.0
        return score

    @staticmethod
    def _symbol_search_terms(ticker: str, metadata: Optional[dict] = None) -> list[str]:
        """Build Alpha Vantage search keywords from ticker and NSE metadata."""
        metadata = metadata or {}
        root = str(ticker).replace(".NS", "").strip()
        terms = [root]
        for key in ("company_name", "nse_symbol", "isin"):
            value = str(metadata.get(key, "")).strip()
            if value:
                terms.append(value)

        cleaned_terms = []
        for term in terms:
            clean = re.sub(r"\s+", " ", term).strip()
            if clean and clean not in cleaned_terms:
                cleaned_terms.append(clean)
        return cleaned_terms

    def discover_symbol(self, ticker: str, metadata: Optional[dict] = None) -> Optional[str]:
        """
        Resolve a project ticker through Alpha Vantage SYMBOL_SEARCH.

        Results are cached in resolved_symbols.json so a Colab rebuild does not
        spend API calls rediscovering the same Nifty 500 symbols.
        """
        base = str(ticker).strip()
        root = base.replace(".NS", "")
        if not root:
            return None

        with self._symbol_lock:
            cached = self._resolved_symbols.get(base)
        if cached:
            return cached

        all_matches = []
        for term in self._symbol_search_terms(base, metadata):
            try:
                payload = self._fetch_symbol_search(term)
            except Exception as exc:
                log.warning("Alpha Vantage symbol search failed for %s using '%s': %s", base, term, exc)
                continue

            service_message = self._alpha_vantage_message(payload)
            if service_message:
                log.warning(
                    "Alpha Vantage symbol search response for %s using '%s': %s",
                    base,
                    term,
                    service_message,
                )
                continue

            matches = payload.get("bestMatches", [])
            if isinstance(matches, list) and matches:
                all_matches.extend(matches)

        if not all_matches:
            log.warning("Alpha Vantage symbol search returned no usable matches for %s.", base)
            return None

        ranked = sorted(
            all_matches,
            key=lambda match: self._score_symbol_match(
                base,
                match,
                company_name=(metadata or {}).get("company_name", ""),
            ),
            reverse=True,
        )
        best = ranked[0]
        score = self._score_symbol_match(
            base,
            best,
            company_name=(metadata or {}).get("company_name", ""),
        )
        symbol = str(best.get("1. symbol", "")).strip()
        if not symbol or score <= 0:
            log.warning("Alpha Vantage symbol search found no usable India match for %s.", base)
            return None

        with self._symbol_lock:
            self._resolved_symbols[base] = symbol
            root_key = base.replace(".NS", "")
            self._resolved_symbols[root_key] = symbol
            self._save_resolved_symbols()
        log.info(
            "Alpha Vantage symbol resolved: %s -> %s (%s, %s)",
            base,
            symbol,
            best.get("4. region", ""),
            best.get("8. currency", ""),
        )
        return symbol

    def warm_symbol_cache(
        self,
        tickers: list[str],
        workers: int = DEFAULT_WORKERS,
        ticker_metadata: Optional[dict[str, dict]] = None,
    ) -> dict[str, str]:
        """Resolve many tickers up front and persist the cache."""
        unique = _dedupe_tickers(tickers)
        worker_count = max(1, int(workers or 1))
        ticker_metadata = ticker_metadata or {}
        resolved = {}
        log.info("Resolving Alpha Vantage symbols for %d tickers ...", len(unique))

        def warm_one(ticker: str) -> tuple[str, Optional[str]]:
            if ticker in self.symbol_map:
                return ticker, self.symbol_map[ticker]
            with self._symbol_lock:
                cached = self._resolved_symbols.get(ticker)
            if cached:
                return ticker, cached
            return ticker, self.discover_symbol(ticker, metadata=ticker_metadata.get(ticker, {}))

        if worker_count == 1:
            iterator = (warm_one(ticker) for ticker in unique)
        else:
            executor = ThreadPoolExecutor(max_workers=worker_count)
            futures = {executor.submit(warm_one, ticker): ticker for ticker in unique}
            iterator = ((futures[future], future.result()) for future in as_completed(futures))

        try:
            for idx, result in enumerate(iterator, start=1):
                if worker_count == 1:
                    ticker, symbol = result
                else:
                    _, (ticker, symbol) = result
                if symbol:
                    resolved[ticker] = symbol
                if idx % 25 == 0 or idx == len(unique):
                    log.info(
                        "  Alpha Vantage symbol resolution: %d/%d checked, %d resolved",
                        idx,
                        len(unique),
                        len(resolved),
                    )
        finally:
            if worker_count > 1:
                executor.shutdown(wait=True, cancel_futures=False)
        return resolved

    def _throttle_if_needed(self) -> None:
        """Respect the configured API request budget across worker threads."""
        if not self.max_requests_per_minute or self.max_requests_per_minute <= 0:
            return
        with self._request_lock:
            now = time.monotonic()
            window_start = now - 60.0
            self._request_timestamps = [
                ts for ts in self._request_timestamps
                if ts >= window_start
            ]
            if len(self._request_timestamps) >= self.max_requests_per_minute:
                sleep_for = 60.0 - (now - self._request_timestamps[0]) + 0.05
                if sleep_for > 0:
                    time.sleep(sleep_for)
                now = time.monotonic()
                window_start = now - 60.0
                self._request_timestamps = [
                    ts for ts in self._request_timestamps
                    if ts >= window_start
                ]
            self._request_timestamps.append(time.monotonic())

    def _fetch_text(self, function: str, symbol: str, datatype: str = "json", **params) -> str:
        suffix = "csv" if datatype == "csv" else "json"
        cache_path = self._cache_path(function, symbol, suffix)
        if os.path.exists(cache_path):
            with open(cache_path, "r", encoding="utf-8") as fh:
                return fh.read()

        query = {
            "function": function,
            "symbol": symbol,
            "apikey": self.api_key,
            **params,
        }
        if datatype == "csv":
            query["datatype"] = "csv"
        url = f"{ALPHA_VANTAGE_BASE_URL}?{urllib.parse.urlencode(query)}"
        self._throttle_if_needed()
        with urllib.request.urlopen(url, timeout=45) as response:
            text = response.read().decode("utf-8")

        with open(cache_path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return text

    def get_daily_adjusted_close(self, ticker: str) -> pd.Series:
        """Fetch full daily adjusted close history for one ticker."""
        symbol = self.resolve_symbol(ticker)
        text = self._fetch_text(
            "TIME_SERIES_DAILY_ADJUSTED",
            symbol,
            datatype="csv",
            outputsize="full",
        )
        from io import StringIO

        frame = pd.read_csv(StringIO(text))
        if frame.empty or "timestamp" not in frame.columns:
            log.warning("Alpha Vantage returned no daily prices for %s (%s).", ticker, symbol)
            return pd.Series(dtype=float)
        price_col = "adjusted_close" if "adjusted_close" in frame.columns else "close"
        if price_col not in frame.columns:
            log.warning("Alpha Vantage daily price response missing close columns for %s.", ticker)
            return pd.Series(dtype=float)
        series = pd.Series(
            pd.to_numeric(frame[price_col], errors="coerce").to_numpy(dtype=float),
            index=pd.to_datetime(frame["timestamp"], errors="coerce"),
            name=ticker,
        )
        return series.dropna().sort_index()

    def get_json(self, function: str, ticker: str) -> dict:
        """Fetch one Alpha Vantage JSON endpoint for a ticker."""
        symbol = self.resolve_symbol(ticker)
        text = self._fetch_text(function, symbol, datatype="json")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            log.warning("Alpha Vantage returned invalid JSON for %s/%s.", function, ticker)
            return {}
        if any(key in payload for key in ("Note", "Information", "Error Message")):
            message = payload.get("Note") or payload.get("Information") or payload.get("Error Message")
            log.warning("Alpha Vantage %s/%s response: %s", function, ticker, message)
        return payload if isinstance(payload, dict) else {}


# =============================================================================
# STEP 1 — PRICE DATA LOADER
# =============================================================================

class PriceLoader:
    """
    Loads and caches adjusted close price history for all tickers
    and sector benchmark ETFs.
    """

    def __init__(
        self,
        tickers: list,
        benchmark_etfs: dict,
        start: str,
        end: str,
        provider: str = "yfinance",
        alpha_vantage_client: AlphaVantageClient | None = None,
        workers: int = DEFAULT_WORKERS,
    ):
        self.tickers = tickers
        self.benchmark_etfs = benchmark_etfs
        self.start = start
        # Rolling 12-month features need history before the first rebalance.
        # 550 calendar days safely covers 252 trading observations.
        self.history_start = (
            datetime.strptime(start, "%Y-%m-%d") - timedelta(days=550)
        ).strftime("%Y-%m-%d")
        self.provider = provider
        self.alpha_vantage_client = alpha_vantage_client
        self.workers = max(1, int(workers or 1))
        # Add 1 year buffer for forward return computation
        self.end = (
            datetime.strptime(end, "%Y-%m-%d") + timedelta(days=400)
        ).strftime("%Y-%m-%d")
        self._price_cache: Optional[pd.DataFrame] = None
        self._volume_cache: Optional[pd.DataFrame] = None
        self._bench_cache: Optional[pd.DataFrame] = None
        self._active_tickers: list[str] = []

    def load(self) -> None:
        if self.provider == "alpha_vantage":
            self._load_from_alpha_vantage()
            return

        log.info("Loading price history for %d tickers ...", len(self.tickers))
        raw = yf.download(
            self.tickers, start=self.history_start, end=self.end,
            auto_adjust=True, progress=False, threads=self.workers
        )
        if raw is None or raw.empty:
            self._price_cache = pd.DataFrame()
            self._active_tickers = []
            log.warning("No usable yfinance price history returned for requested tickers.")
        elif isinstance(raw.columns, pd.MultiIndex):
            self._price_cache = raw["Close"]
            self._volume_cache = raw["Volume"] if "Volume" in raw.columns.get_level_values(0) else pd.DataFrame()
        elif "Close" in raw.columns:
            self._price_cache = raw[["Close"]].rename(columns={"Close": self.tickers[0]})
            self._volume_cache = (
                raw[["Volume"]].rename(columns={"Volume": self.tickers[0]})
                if "Volume" in raw.columns
                else pd.DataFrame()
            )
        else:
            self._price_cache = pd.DataFrame()
            self._active_tickers = []
            log.warning("yfinance price response did not include Close prices.")
        if not self._price_cache.empty:
            self._price_cache.index = pd.to_datetime(self._price_cache.index)
            self._active_tickers = [
                ticker for ticker in self._price_cache.columns
                if self._price_cache[ticker].notna().any()
            ]
        if self._volume_cache is None:
            self._volume_cache = pd.DataFrame()
        elif not self._volume_cache.empty:
            self._volume_cache.index = pd.to_datetime(self._volume_cache.index)
        missing_tickers = [
            ticker for ticker in self.tickers
            if ticker not in self._active_tickers
        ]
        if missing_tickers:
            log.warning(
                "Skipping %d tickers with no usable price history: %s",
                len(missing_tickers),
                ", ".join(missing_tickers[:20]) + (" ..." if len(missing_tickers) > 20 else ""),
            )

        log.info("Loading benchmark ETF prices ...")
        etf_tickers = list(set(self.benchmark_etfs.values()))
        bench_raw = yf.download(
            etf_tickers, start=self.start, end=self.end,
            auto_adjust=True, progress=False, threads=self.workers
        )
        if bench_raw is None or bench_raw.empty:
            self._bench_cache = pd.DataFrame()
            log.warning("No usable yfinance benchmark price history returned.")
        elif isinstance(bench_raw.columns, pd.MultiIndex):
            self._bench_cache = bench_raw["Close"]
        elif "Close" in bench_raw.columns:
            self._bench_cache = bench_raw[["Close"]].rename(
                columns={"Close": etf_tickers[0]}
            )
        else:
            self._bench_cache = pd.DataFrame()
            log.warning("yfinance benchmark response did not include Close prices.")
        if not self._bench_cache.empty:
            self._bench_cache.index = pd.to_datetime(self._bench_cache.index)
        log.info("Price data loaded. Shape: %s", self._price_cache.shape)

    def _load_from_alpha_vantage(self) -> None:
        """Load price history from cached Alpha Vantage daily adjusted CSVs."""
        if self.alpha_vantage_client is None:
            raise ValueError("alpha_vantage_client is required when price provider is alpha_vantage.")

        start_ts = pd.Timestamp(self.history_start)
        end_ts = pd.Timestamp(self.end)
        log.info("Loading Alpha Vantage price history for %d tickers ...", len(self.tickers))
        price_series = {}

        def fetch_price(ticker: str) -> tuple[str, pd.Series]:
            try:
                series = self.alpha_vantage_client.get_daily_adjusted_close(ticker)
            except Exception as exc:
                log.warning("Alpha Vantage price load failed for %s: %s", ticker, exc)
                return ticker, pd.Series(dtype=float)
            series = series[(series.index >= start_ts) & (series.index <= end_ts)]
            return ticker, series

        with ThreadPoolExecutor(max_workers=self.workers) as executor:
            futures = [executor.submit(fetch_price, ticker) for ticker in self.tickers]
            for idx, future in enumerate(as_completed(futures), start=1):
                ticker, series = future.result()
                if not series.empty:
                    price_series[ticker] = series
                if idx % 25 == 0 or idx == len(futures):
                    log.info("  Alpha Vantage stock prices: %d/%d", idx, len(futures))

        self._price_cache = pd.DataFrame(price_series).sort_index()
        # The current Alpha Vantage adapter returns adjusted-close Series only.
        # Price features remain available; liquidity stays explicitly missing.
        self._volume_cache = pd.DataFrame()
        self._active_tickers = [
            ticker for ticker in self._price_cache.columns
            if self._price_cache[ticker].notna().any()
        ]

        log.info("Loading Alpha Vantage benchmark price history ...")
        benchmark_series = {}

        benchmarks = sorted(set(self.benchmark_etfs.values()))
        with ThreadPoolExecutor(max_workers=min(self.workers, max(1, len(benchmarks)))) as executor:
            futures = {executor.submit(fetch_price, benchmark): benchmark for benchmark in benchmarks}
            for future in as_completed(futures):
                benchmark, series = future.result()
                if not series.empty:
                    benchmark_series[benchmark] = series
        self._bench_cache = pd.DataFrame(benchmark_series).sort_index()
        log.info("Alpha Vantage price data loaded. Shape: %s", self._price_cache.shape)

    def release_price_memory(self) -> None:
        """Drop cached price panels once all labels and checkpoints are written."""
        self._price_cache = None
        self._volume_cache = None
        self._bench_cache = None
        gc.collect()

    def get_available_tickers(self) -> list[str]:
        """Return tickers with at least one valid price observation."""
        return list(self._active_tickers)

    def get_price_on_or_before(
        self,
        ticker: str,
        as_of_date: pd.Timestamp,
    ) -> tuple[Optional[float], Optional[pd.Timestamp]]:
        """Return the last adjusted close known on or before ``as_of_date``."""

        if self._price_cache is None:
            raise RuntimeError("Call load() first.")
        if ticker not in self._price_cache.columns:
            return None, None
        prices = self._price_cache[ticker].dropna().sort_index()
        prices = prices[prices.index <= pd.Timestamp(as_of_date)]
        if prices.empty:
            return None, None
        value = float(prices.iloc[-1])
        if value <= 0:
            return None, None
        return value, pd.Timestamp(prices.index[-1]).normalize()

    def get_trailing_feature_snapshot(
        self,
        ticker: str,
        as_of_date: pd.Timestamp,
    ):
        """Build rolling price/liquidity inputs using observations known by date."""

        if self._price_cache is None:
            raise RuntimeError("Call load() first.")
        if ticker not in self._price_cache.columns:
            return compute_price_feature_snapshot(pd.DataFrame(), pd.Timestamp(as_of_date))
        close = self._price_cache[ticker].dropna().sort_index()
        rows = pd.DataFrame(
            {
                "date": close.index,
                "effective_close": close.to_numpy(dtype=float),
            }
        )
        if self._volume_cache is not None and ticker in self._volume_cache.columns:
            volume = self._volume_cache[ticker].sort_index()
            rows = rows.merge(
                pd.DataFrame({"date": volume.index, "volume": volume.to_numpy(dtype=float)}),
                on="date",
                how="left",
            )
        rows["adjustment_status"] = "adjusted_close_provider"
        return compute_price_feature_snapshot(rows, pd.Timestamp(as_of_date))

    def get_forward_return(self, ticker: str, from_date: pd.Timestamp,
                           n_days: int) -> Optional[float]:
        """
        Compute n_days forward return for ticker starting from from_date.
        Returns None if data is insufficient.
        """
        if self._price_cache is None:
            raise RuntimeError("Call load() first.")
        if ticker not in self._price_cache.columns:
            return None
        prices = self._price_cache[ticker].dropna()
        future_idx = prices.index.searchsorted(from_date)
        end_idx = future_idx + n_days
        if end_idx >= len(prices):
            return None
        p_start = prices.iloc[future_idx]
        p_end = prices.iloc[end_idx]
        if p_start <= 0:
            return None
        return float((p_end - p_start) / p_start)

    def get_benchmark_return(self, etf: str, from_date: pd.Timestamp,
                             n_days: int) -> Optional[float]:
        """Same as get_forward_return but for a benchmark ETF."""
        if self._bench_cache is None:
            raise RuntimeError("Call load() first.")
        candidates = [etf]
        fallback = self.benchmark_etfs.get("Unknown")
        if fallback and fallback not in candidates:
            candidates.append(fallback)

        for candidate in candidates:
            if candidate in self._bench_cache.columns:
                prices = self._bench_cache[candidate].dropna()
                if prices.empty:
                    continue
                future_idx = prices.index.searchsorted(from_date)
                end_idx = future_idx + n_days
                if end_idx >= len(prices):
                    continue
                p_start = prices.iloc[future_idx]
                p_end = prices.iloc[end_idx]
                if p_start <= 0:
                    continue
                return float((p_end - p_start) / p_start)
        return None

    def get_max_drawdown(self, ticker: str, from_date: pd.Timestamp,
                         n_days: int) -> Optional[float]:
        """Compute maximum drawdown over n_days window."""
        if ticker not in self._price_cache.columns:
            return None
        prices = self._price_cache[ticker].dropna()
        start_idx = prices.index.searchsorted(from_date)
        end_idx = start_idx + n_days
        if end_idx >= len(prices):
            return None
        window = prices.iloc[start_idx:end_idx]
        rolling_max = window.cummax()
        drawdowns = (window - rolling_max) / rolling_max
        return float(drawdowns.min())


# =============================================================================
# STEP 2 — FUNDAMENTAL DATA LOADER (US: SEC EDGAR XBRL)
# =============================================================================

class SECFundamentalLoader:
    """
    Loads point-in-time fundamental data from SEC EDGAR XBRL.
    Uses secfsdstools if available, falls back to yfinance for
    smaller universes or when EDGAR data is not yet downloaded.

    IMPORTANT: The SEC EDGAR XBRL data is the ground truth for point-in-time
    correctness. Filing dates in EDGAR are exact — we know precisely when
    each number became publicly available.

    HOW TO GET THE EDGAR DATA:
    1. Install: pip install secfsdstools
    2. First run (downloads all quarterly zip files since 2009 — ~3GB):
         from secfsdstools.u_update import Updater
         Updater().update()
    3. Then this class reads from the local SQLite cache automatically.
    """

    def __init__(
        self,
        use_secfsds: bool = True,
        market: str = "US",
        provider: str = "auto",
        alpha_vantage_client: AlphaVantageClient | None = None,
        ticker_metadata: Optional[dict[str, dict]] = None,
        price_loader: PriceLoader | None = None,
    ):
        self.use_secfsds = use_secfsds
        self.market = market
        self.provider = provider
        self.alpha_vantage_client = alpha_vantage_client
        self.ticker_metadata = ticker_metadata or {}
        self.price_loader = price_loader
        self._secfsds_available = False
        self._sec_cfg = None
        self._sec_db_path = None
        self._sec_index_cache = {}
        self._yf_info_cache = {}
        self._yf_statement_cache = {}
        self._yf_cache_lock = threading.Lock()
        self._alpha_payload_cache = {}
        self._alpha_cache_lock = threading.Lock()
        if provider != "alpha_vantage":
            self._check_secfsds()

    def _check_secfsds(self):
        try:
            from secfsdstools.a_config.configmgt import ConfigurationManager

            self._sec_cfg = ConfigurationManager.read_config_file()
            self._sec_db_path = os.path.join(self._sec_cfg.db_dir, "secfsdstools.db")
            self._secfsds_available = True
            log.info("secfsdstools found. Will use SEC EDGAR XBRL data at %s.", self._sec_db_path)
        except ImportError:
            log.warning(
                "secfsdstools not installed. Falling back to yfinance fundamentals.\n"
                "  For production: pip install secfsdstools && python -c "
                "'from secfsdstools.u_update import Updater; Updater().update()'"
            )
        except Exception as e:
            log.warning("secfsdstools configuration is unavailable (%s). Falling back to yfinance.", e)

    def get_filing_fundamentals(self, ticker: str,
                                as_of_date: pd.Timestamp) -> Optional[dict]:
        """
        Returns fundamental metrics available ON or BEFORE as_of_date
        for the given ticker. Uses the most recent filing whose date
        is <= (as_of_date - FILING_LAG_DAYS).

        Returns a dict of metric_name -> value, or None if insufficient data.
        """
        if self.provider == "alpha_vantage":
            return self._load_from_alpha_vantage(ticker, as_of_date)
        if self.provider == "yfinance":
            return self._load_from_yfinance(ticker, as_of_date)
        if self._secfsds_available and self.use_secfsds and self.market == "US":
            return self._load_from_secfsds(ticker, as_of_date)
        if self.market == "US":
            # Automatic current-statement fallback contaminates historical rows.
            # Callers may still request provider="yfinance" explicitly for an
            # exploratory current snapshot, but the PIT builder fails closed.
            log.debug("No SEC PIT source is available for %s on %s.", ticker, as_of_date)
            return None
        return self._load_from_yfinance(ticker, as_of_date)

    def _load_from_secfsds(self, ticker: str,
                            as_of_date: pd.Timestamp) -> Optional[dict]:
        """Load from local EDGAR XBRL database via secfsdstools."""
        try:
            cutoff = as_of_date - timedelta(days=FILING_LAG_DAYS)
            filings = self._get_candidate_filings(ticker, cutoff)
            if filings.empty:
                return None
            return self._extract_metrics_from_filings(ticker, filings, as_of_date=as_of_date)

        except Exception as e:
            log.debug("secfsdstools error for %s: %s", ticker, e)
            return None

    def _get_candidate_filings(self, ticker: str, cutoff: pd.Timestamp) -> pd.DataFrame:
        """Return recent 10-K/10-Q filings for the resolved ticker CIK up to cutoff."""
        cik = self._resolve_cik_for_ticker(ticker)
        if cik is None or not self._sec_db_path or not os.path.exists(self._sec_db_path):
            return pd.DataFrame()

        filed_cutoff = int(cutoff.strftime("%Y%m%d"))
        query = """
            SELECT adsh, cik, name, form, filed, period, fullPath
            FROM index_parquet_reports
            WHERE cik = ?
              AND form IN ('10-K', '10-Q')
              AND filed <= ?
            ORDER BY filed DESC
            LIMIT 12
        """
        with sqlite3.connect(self._sec_db_path) as conn:
            df = pd.read_sql_query(query, conn, params=[cik, filed_cutoff])
        return df

    def _resolve_cik_for_ticker(self, ticker: str) -> Optional[int]:
        """Resolve a US ticker to CIK using metadata when available, otherwise fallback hints."""
        if ticker in self._sec_index_cache:
            return self._sec_index_cache[ticker]

        ticker_norm = ticker.upper()
        metadata = dict(self.ticker_metadata.get(ticker, {}))
        if not any(metadata.get(key) for key in ("longName", "shortName", "displayName", "company_name")):
            metadata.update(self._get_yf_metadata(ticker))
        candidate_names = [
            metadata.get("longName"),
            metadata.get("shortName"),
            metadata.get("displayName"),
            metadata.get("company_name"),
        ]

        cik = None
        for name in candidate_names:
            cik = self._find_cik_by_company_name(name)
            if cik is not None:
                break

        if cik is None:
            cik = US_TICKER_CIK_FALLBACK.get(ticker_norm)

        if cik is not None:
            self._sec_index_cache[ticker] = int(cik)
        return cik

    def _get_yf_metadata(self, ticker: str) -> dict:
        """Cache yfinance metadata; return empty dict when network/info is unavailable."""
        if ticker in self._yf_info_cache:
            return self._yf_info_cache[ticker]

        metadata = {}
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                info = yf.Ticker(ticker).info or {}
            if isinstance(info, dict):
                metadata = info
        except Exception as e:
            log.debug("yfinance metadata lookup failed for %s: %s", ticker, e)

        self._yf_info_cache[ticker] = metadata
        return metadata

    def _find_cik_by_company_name(self, company_name: Optional[str]) -> Optional[int]:
        """Fuzzy lookup against the local SEC index by company name."""
        if not company_name or not self._sec_db_path or not os.path.exists(self._sec_db_path):
            return None

        normalized = self._normalize_company_name(company_name)
        if not normalized:
            return None

        tokens = [t for t in normalized.split() if len(t) > 2][:4]
        if not tokens:
            return None

        like_clauses = " AND ".join(["upper(name) LIKE ?" for _ in tokens])
        params = [f"%{token}%" for token in tokens]
        query = f"""
            SELECT cik, name, COUNT(*) AS filings
            FROM index_parquet_reports
            WHERE {like_clauses}
            GROUP BY cik, name
            ORDER BY filings DESC, cik ASC
            LIMIT 5
        """
        with sqlite3.connect(self._sec_db_path) as conn:
            matches = pd.read_sql_query(query, conn, params=params)

        if matches.empty:
            return None
        return int(matches.iloc[0]["cik"])

    @staticmethod
    def _normalize_company_name(name: str) -> str:
        """Normalize legal suffixes/punctuation to improve SEC index matching."""
        text = re.sub(r"[^A-Za-z0-9 ]+", " ", str(name).upper())
        suffixes = {
            " INCORPORATED": " INC",
            " CORPORATION": " CORP",
            " COMPANY": " CO",
            " LIMITED": " LTD",
            " PUBLIC LIMITED COMPANY": " PLC",
        }
        for src, dst in suffixes.items():
            text = text.replace(src, dst)
        text = re.sub(r"\bCLASS [A-Z]\b", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text

    def _extract_metrics_from_filings(
        self,
        ticker: str,
        filings: pd.DataFrame,
        *,
        as_of_date: pd.Timestamp | None = None,
    ) -> Optional[dict]:
        """Load recent SEC filings and compute model features from point-in-time fundamentals."""
        snapshots = []
        for _, filing in filings.iterrows():
            snapshot = self._build_sec_filing_snapshot(filing)
            if snapshot:
                snapshots.append(snapshot)
            if len(snapshots) >= 4:
                break

        if not snapshots:
            return None

        latest = snapshots[0]
        prev1 = snapshots[1] if len(snapshots) > 1 else {}
        prev2 = snapshots[2] if len(snapshots) > 2 else {}

        sg = self._first_valid

        rev_0 = latest.get("revenue", np.nan)
        rev_1 = sg(prev1.get("revenue"), prev1.get("revenue_same_qtrs"), np.nan)
        rev_2 = sg(prev2.get("revenue"), prev2.get("revenue_same_qtrs"), np.nan)

        ni_0 = latest.get("net_income", np.nan)
        ni_1 = prev1.get("net_income", np.nan)

        op_inc = latest.get("operating_income", np.nan)
        gross = latest.get("gross_profit", np.nan)
        interest = latest.get("interest_expense", np.nan)
        ebitda = latest.get("ebitda", np.nan)

        total_assets = latest.get("total_assets", np.nan)
        total_debt = latest.get("total_debt", np.nan)
        equity = latest.get("equity", np.nan)
        cash = latest.get("cash", np.nan)
        curr_assets = latest.get("current_assets", np.nan)
        curr_liab = latest.get("current_liabilities", np.nan)

        ocf = latest.get("ocf", np.nan)
        capex = latest.get("capex", np.nan)
        fcf = ocf - abs(capex) if pd.notna(ocf) and pd.notna(capex) else np.nan

        ocf_1 = prev1.get("ocf", np.nan)
        capex_1 = prev1.get("capex", np.nan)
        fcf_1 = ocf_1 - abs(capex_1) if pd.notna(ocf_1) and pd.notna(capex_1) else np.nan

        ocf_2 = prev2.get("ocf", np.nan)
        capex_2 = prev2.get("capex", np.nan)
        fcf_2 = ocf_2 - abs(capex_2) if pd.notna(ocf_2) and pd.notna(capex_2) else np.nan

        def safe_div(a, b, default=np.nan):
            if pd.notna(a) and pd.notna(b) and b not in (0, 0.0):
                return a / b
            return default

        def cagr(v0, v_n, n_years):
            if pd.notna(v0) and pd.notna(v_n) and v0 > 0 and v_n > 0 and n_years > 0:
                return (v0 / v_n) ** (1 / n_years) - 1
            return np.nan

        roe = safe_div(ni_0, equity)
        roa = safe_div(ni_0, total_assets)
        roic = safe_div(op_inc * (1 - 0.21), (equity + total_debt - cash))

        operating_margin = safe_div(op_inc, rev_0)
        gross_margin = safe_div(gross, rev_0)
        fcf_conversion = safe_div(fcf, ni_0)
        ocf_ebitda = safe_div(ocf, ebitda)

        revenue_cagr = cagr(rev_0, rev_2, 2)
        revenue_accel = safe_div(rev_0 - rev_1, abs(rev_1)) - safe_div(rev_1 - rev_2, abs(rev_2))
        eps_growth = cagr(ni_0, ni_1, 1)
        fcf_growth = cagr(fcf, fcf_2, 2) if pd.notna(fcf) and pd.notna(fcf_2) else np.nan

        debt_equity = safe_div(total_debt, equity)
        current_ratio = safe_div(curr_assets, curr_liab)
        net_debt = (total_debt - cash) if pd.notna(total_debt) and pd.notna(cash) else np.nan
        net_debt_ebitda = safe_div(net_debt, ebitda)
        interest_coverage = safe_div(op_inc, abs(interest))

        price = None
        price_as_of_date = None
        decision_date = pd.Timestamp(as_of_date).normalize() if as_of_date is not None else None
        if self.price_loader is not None and decision_date is not None:
            price, price_as_of_date = self.price_loader.get_price_on_or_before(ticker, decision_date)
        shares_outstanding = latest.get("shares_outstanding", np.nan)
        mkt_cap = (
            float(price) * float(shares_outstanding)
            if price is not None and pd.notna(shares_outstanding) and float(shares_outstanding) > 0
            else np.nan
        )
        pe = safe_div(mkt_cap, ni_0)
        pb = safe_div(mkt_cap, equity)
        ps = safe_div(mkt_cap, rev_0)
        ev = (mkt_cap if pd.notna(mkt_cap) else np.nan)
        if pd.notna(ev):
            ev = ev + (total_debt if pd.notna(total_debt) else 0) - (cash if pd.notna(cash) else 0)
        price_fcf = safe_div(mkt_cap, fcf) if pd.notna(fcf) else np.nan
        ev_ebitda = safe_div(ev, ebitda)
        peg = safe_div(pe, (eps_growth * 100)) if pd.notna(eps_growth) and eps_growth > 0 else np.nan
        sector, sector_as_of_date, sector_available_at = self._point_in_time_sector(ticker, decision_date)

        def annual_map(key: str) -> dict[str, float]:
            return {
                str(snapshot.get("period")): snapshot.get(key, np.nan)
                for snapshot in snapshots
            }

        phase1_inputs = {
            "annual_total_assets": annual_map("total_assets"),
            "annual_total_liabilities": annual_map("total_liabilities"),
            "annual_retained_earnings": annual_map("retained_earnings"),
            "annual_current_assets": annual_map("current_assets"),
            "annual_current_liabilities": annual_map("current_liabilities"),
            "annual_total_debt": annual_map("total_debt"),
            "annual_shares_outstanding": annual_map("shares_outstanding"),
            "annual_revenue": annual_map("revenue"),
            "annual_gross_profit": annual_map("gross_profit"),
            "annual_operating_income": annual_map("operating_income"),
            "annual_net_income": annual_map("net_income"),
            "annual_operating_cash_flow": annual_map("ocf"),
            "annual_capex": annual_map("capex"),
            "annual_dividends_paid": annual_map("dividends_paid"),
            "annual_stock_repurchases": annual_map("stock_repurchases"),
            "annual_stock_issuance": annual_map("stock_issuance"),
            "market_cap": mkt_cap,
        }
        phase1_factors = derive_statement_factors(phase1_inputs, sector=sector)

        filing_period = pd.to_datetime(str(latest.get("period")), format="%Y%m%d", errors="coerce")
        filing_available = pd.to_datetime(str(latest.get("filed")), format="%Y%m%d", errors="coerce")
        metadata = self.ticker_metadata.get(ticker, {})

        return {
            "sector": sector,
            "market_cap": float(mkt_cap) if pd.notna(mkt_cap) else np.nan,
            "roe": roe,
            "roa": roa,
            "roic": roic,
            "operating_margin": operating_margin,
            "gross_margin": gross_margin,
            "fcf_conversion": fcf_conversion,
            "ocf_ebitda": ocf_ebitda,
            "revenue_cagr": revenue_cagr,
            "revenue_acceleration": revenue_accel,
            "eps_growth": eps_growth,
            "fcf_growth": fcf_growth,
            "debt_to_equity": debt_equity,
            "current_ratio": current_ratio,
            "net_debt_ebitda": net_debt_ebitda,
            "interest_coverage": interest_coverage,
            "pe_ratio": float(pe) if pd.notna(pe) else np.nan,
            "pb_ratio": float(pb) if pd.notna(pb) else np.nan,
            "ps_ratio": float(ps) if pd.notna(ps) else np.nan,
            "ev_ebitda": ev_ebitda,
            "price_to_fcf": price_fcf,
            "peg_ratio": peg,
            "revenue_ttm": float(rev_0) if pd.notna(rev_0) else np.nan,
            "net_income_ttm": float(ni_0) if pd.notna(ni_0) else np.nan,
            "fcf_ttm": float(fcf) if pd.notna(fcf) else np.nan,
            "shares_outstanding": float(shares_outstanding) if pd.notna(shares_outstanding) else np.nan,
            "fundamental_period_end": filing_period,
            "fundamental_available_at": filing_available,
            "price_as_of_date": price_as_of_date,
            "sector_as_of_date": sector_as_of_date,
            "sector_available_at": sector_available_at,
            "membership_effective_from": metadata.get("membership_effective_from", pd.NaT),
            "membership_effective_to": metadata.get("membership_effective_to", pd.NaT),
            "membership_available_at": metadata.get("membership_available_at", pd.NaT),
            **phase1_factors,
        }

    def _point_in_time_sector(
        self,
        ticker: str,
        decision_date: pd.Timestamp | None,
    ) -> tuple[str, pd.Timestamp | None, pd.Timestamp | None]:
        """Resolve sector only from metadata whose availability is known."""

        metadata = self.ticker_metadata.get(ticker, {})
        candidates = metadata.get("sector_history", [])
        if isinstance(candidates, list) and decision_date is not None:
            eligible = []
            for item in candidates:
                if not isinstance(item, dict):
                    continue
                available = pd.to_datetime(item.get("available_at"), errors="coerce")
                effective = pd.to_datetime(item.get("effective_from"), errors="coerce")
                if pd.notna(available) and available <= decision_date and (pd.isna(effective) or effective <= decision_date):
                    eligible.append((available, effective, item))
            if eligible:
                available, effective, item = sorted(eligible, key=lambda value: value[0])[-1]
                sector = resolve_market_sector(self.market, ticker, item.get("sector"))
                return sector, pd.Timestamp(effective) if pd.notna(effective) else None, pd.Timestamp(available)

        available = pd.to_datetime(metadata.get("sector_available_at"), errors="coerce")
        effective = pd.to_datetime(metadata.get("sector_as_of_date"), errors="coerce")
        if decision_date is not None and pd.notna(available) and available <= decision_date:
            sector = resolve_market_sector(self.market, ticker, metadata.get("sector"))
            return sector, pd.Timestamp(effective) if pd.notna(effective) else None, pd.Timestamp(available)
        return "Unknown", None, None

    def _build_sec_filing_snapshot(self, filing_row: pd.Series) -> Optional[dict]:
        """Extract the raw statement values needed from a single filing."""
        try:
            merged = self._load_sec_pre_num_frame(
                filing_path=filing_row["fullPath"],
                adsh=filing_row["adsh"],
                statements=["BS", "IS", "CF"],
            )
            if merged.empty:
                return None

            # Drop subsidiary and segment rows; the main consolidated statement is what
            # we want for ranking features.
            merged = merged[merged["coreg"].isna() | (merged["coreg"] == "")]
            if "segments" in merged.columns:
                merged = merged[merged["segments"].isna() | (merged["segments"] == "")]

            period = int(filing_row["period"])

            revenue, revenue_qtrs = self._statement_value(
                merged, "IS",
                ["RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet", "Revenues"],
                period,
                prefer_max_qtrs=True,
            )
            net_income, _ = self._statement_value(
                merged, "IS",
                ["NetIncomeLoss", "ProfitLoss"],
                period,
                prefer_max_qtrs=True,
            )
            operating_income, _ = self._statement_value(
                merged, "IS",
                ["OperatingIncomeLoss"],
                period,
                prefer_max_qtrs=True,
            )
            gross_profit, _ = self._statement_value(
                merged, "IS",
                ["GrossProfit"],
                period,
                prefer_max_qtrs=True,
            )
            interest_expense, _ = self._statement_value(
                merged, "IS",
                ["InterestExpense", "InterestAndDebtExpense"],
                period,
                prefer_max_qtrs=True,
            )
            depreciation, _ = self._statement_value(
                merged, "CF",
                ["DepreciationDepletionAndAmortization", "Depreciation", "DepreciationAmortizationAndAccretionNet"],
                period,
                prefer_max_qtrs=True,
            )
            ebitda = (
                operating_income + depreciation
                if pd.notna(operating_income) and pd.notna(depreciation)
                else np.nan
            )

            total_assets, _ = self._statement_value(merged, "BS", ["Assets"], period, qtrs=0)
            total_liabilities, _ = self._statement_value(merged, "BS", ["Liabilities"], period, qtrs=0)
            retained_earnings, _ = self._statement_value(
                merged,
                "BS",
                ["RetainedEarningsAccumulatedDeficit", "RetainedEarnings"],
                period,
                qtrs=0,
            )
            shares_outstanding, _ = self._statement_value(
                merged,
                "BS",
                [
                    "CommonStockSharesOutstanding",
                    "EntityCommonStockSharesOutstanding",
                    "CommonStockSharesIssued",
                ],
                period,
                qtrs=0,
            )
            equity, _ = self._statement_value(
                merged, "BS",
                [
                    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                    "StockholdersEquity",
                    "CommonStocksIncludingAdditionalPaidInCapital",
                ],
                period,
                qtrs=0,
            )
            if pd.isna(equity) and pd.notna(total_assets) and pd.notna(total_liabilities):
                equity = total_assets - total_liabilities

            cash, _ = self._statement_value(
                merged, "BS",
                [
                    "CashAndCashEquivalentsAtCarryingValue",
                    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
                ],
                period,
                qtrs=0,
            )
            current_assets, _ = self._statement_value(merged, "BS", ["AssetsCurrent"], period, qtrs=0)
            current_liabilities, _ = self._statement_value(merged, "BS", ["LiabilitiesCurrent"], period, qtrs=0)

            long_term_debt, _ = self._statement_value(
                merged, "BS",
                ["LongTermDebtNoncurrent", "LongTermDebtAndFinanceLeaseObligations"],
                period,
                qtrs=0,
            )
            short_term_debt, _ = self._statement_value(
                merged, "BS",
                ["LongTermDebtCurrent", "ShortTermBorrowings", "CommercialPaper"],
                period,
                qtrs=0,
            )
            total_debt, _ = self._statement_value(
                merged, "BS",
                ["LongTermDebtAndCapitalLeaseObligations", "DebtAndCapitalLeaseObligations"],
                period,
                qtrs=0,
            )
            if pd.isna(total_debt):
                debt_parts = [x for x in [long_term_debt, short_term_debt] if pd.notna(x)]
                total_debt = sum(debt_parts) if debt_parts else np.nan

            ocf, _ = self._statement_value(
                merged, "CF",
                [
                    "NetCashProvidedByUsedInOperatingActivities",
                    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
                ],
                period,
                prefer_max_qtrs=True,
            )
            capex, _ = self._statement_value(
                merged, "CF",
                [
                    "PaymentsToAcquirePropertyPlantAndEquipment",
                    "CapitalExpendituresIncurredButNotYetPaid",
                    "PaymentsToAcquireProductiveAssets",
                ],
                period,
                prefer_max_qtrs=True,
            )
            dividends_paid, _ = self._statement_value(
                merged,
                "CF",
                [
                    "PaymentsOfDividends",
                    "PaymentsOfDividendsCommonStock",
                    "PaymentsOfOrdinaryDividends",
                ],
                period,
                prefer_max_qtrs=True,
            )
            stock_repurchases, _ = self._statement_value(
                merged,
                "CF",
                [
                    "PaymentsForRepurchaseOfCommonStock",
                    "PaymentsForRepurchaseOfEquity",
                    "PaymentsForRepurchaseOfStock",
                ],
                period,
                prefer_max_qtrs=True,
            )
            stock_issuance, _ = self._statement_value(
                merged,
                "CF",
                [
                    "ProceedsFromStockOptionsExercised",
                    "ProceedsFromIssuanceOfCommonStock",
                    "ProceedsFromIssuanceOrSaleOfEquity",
                ],
                period,
                prefer_max_qtrs=True,
            )

            return {
                "adsh": filing_row["adsh"],
                "filed": int(filing_row["filed"]),
                "form": filing_row["form"],
                "period": period,
                "revenue": revenue,
                "revenue_same_qtrs": revenue,
                "revenue_qtrs": revenue_qtrs,
                "net_income": net_income,
                "operating_income": operating_income,
                "gross_profit": gross_profit,
                "interest_expense": interest_expense,
                "ebitda": ebitda,
                "total_assets": total_assets,
                "total_liabilities": total_liabilities,
                "retained_earnings": retained_earnings,
                "shares_outstanding": shares_outstanding,
                "total_debt": total_debt,
                "equity": equity,
                "cash": cash,
                "current_assets": current_assets,
                "current_liabilities": current_liabilities,
                "ocf": ocf,
                "capex": capex,
                "dividends_paid": dividends_paid,
                "stock_repurchases": stock_repurchases,
                "stock_issuance": stock_issuance,
            }
        except Exception as e:
            log.debug("Failed to parse SEC filing %s: %s", filing_row.get("adsh"), e)
            return None

    @staticmethod
    def _load_sec_pre_num_frame(
        filing_path: str,
        adsh: str,
        statements: list[str],
    ) -> pd.DataFrame:
        """
        Load a single SEC filing directly from local parquet files.

        This avoids importing secfsdstools container modules, which trigger the
        package's auto-update hook and can stumble into corrupted quarterly zip
        caches even when the local parquet data is already present.
        """
        pre_path = os.path.join(filing_path, "pre.txt.parquet")
        num_path = os.path.join(filing_path, "num.txt.parquet")
        if not os.path.exists(pre_path) or not os.path.exists(num_path):
            return pd.DataFrame()

        filters = [
            ("adsh", "in", [adsh]),
            ("stmt", "in", statements),
        ]
        pre_df = pd.read_parquet(pre_path, filters=filters)
        num_df = pd.read_parquet(num_path, filters=[("adsh", "in", [adsh])])
        if pre_df.empty or num_df.empty:
            return pd.DataFrame()
        return pd.merge(num_df, pre_df, on=["adsh", "tag", "version"])

    @staticmethod
    def _statement_value(df: pd.DataFrame, stmt: str, tags: list,
                         period: int, qtrs: Optional[int] = None,
                         prefer_max_qtrs: bool = False) -> tuple:
        """Return the first matching numeric value and the qtrs chosen."""
        subset = df[(df["stmt"] == stmt) & (df["ddate"] == period) & (df["tag"].isin(tags))].copy()
        if subset.empty:
            return np.nan, np.nan

        if qtrs is not None:
            subset = subset[subset["qtrs"] == qtrs]
        elif prefer_max_qtrs and subset["qtrs"].notna().any():
            max_qtrs = subset["qtrs"].max()
            subset = subset[subset["qtrs"] == max_qtrs]

        if subset.empty:
            return np.nan, np.nan

        subset = subset.sort_values(["qtrs", "line"], ascending=[False, True])
        row = subset.iloc[0]
        try:
            value = float(row["value"])
        except Exception:
            return np.nan, np.nan
        return value, row.get("qtrs", np.nan)

    @staticmethod
    def _first_valid(*values):
        """Return the first non-null numeric value."""
        for value in values:
            if pd.notna(value):
                return value
        return np.nan

    @staticmethod
    def _alpha_num(report: dict, *keys, default=np.nan) -> float:
        """Parse the first available Alpha Vantage numeric field."""
        for key in keys:
            value = report.get(key)
            if value in (None, "", "None", "none", "-"):
                continue
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                continue
            if pd.notna(parsed):
                return parsed
        return default

    @staticmethod
    def _alpha_reports(payload: dict, cutoff: pd.Timestamp) -> list[dict]:
        """Return annual reports with fiscal dates on or before the cutoff."""
        reports = payload.get("annualReports", [])
        if not isinstance(reports, list):
            return []
        selected = []
        for report in reports:
            if not isinstance(report, dict):
                continue
            fiscal_date = pd.to_datetime(report.get("fiscalDateEnding"), errors="coerce")
            if pd.isna(fiscal_date) or fiscal_date > cutoff:
                continue
            selected.append(report)
        return sorted(selected, key=lambda item: item.get("fiscalDateEnding", ""), reverse=True)

    def _resolve_sector_with_metadata(self, ticker: str, provider_sector: Optional[str]) -> str:
        """Prefer provider sector, then NSE metadata, then market fallback."""
        sector = resolve_market_sector(self.market, ticker, provider_sector)
        if sector != "Unknown":
            return sector
        meta = self.ticker_metadata.get(ticker, {})
        for key in ("sector", "source_sector", "industry"):
            fallback = meta.get(key)
            sector = resolve_market_sector(self.market, ticker, fallback)
            if sector != "Unknown":
                return sector
        return "Unknown"

    def _get_alpha_payloads(self, ticker: str) -> dict:
        """Fetch/cache all Alpha Vantage fundamental payloads for one ticker."""
        with self._alpha_cache_lock:
            cached = self._alpha_payload_cache.get(ticker)
        if cached is not None:
            return cached

        payloads = {
            "overview": self.alpha_vantage_client.get_json("OVERVIEW", ticker),
            "income": self.alpha_vantage_client.get_json("INCOME_STATEMENT", ticker),
            "balance": self.alpha_vantage_client.get_json("BALANCE_SHEET", ticker),
            "cash": self.alpha_vantage_client.get_json("CASH_FLOW", ticker),
        }
        with self._alpha_cache_lock:
            self._alpha_payload_cache[ticker] = payloads
        return payloads

    def _load_from_alpha_vantage(self, ticker: str, as_of_date: pd.Timestamp) -> Optional[dict]:
        """
        Load fundamentals from Alpha Vantage annual statement endpoints.

        Alpha Vantage does not expose filing-date history equivalent to SEC
        EDGAR. We therefore use fiscal period endings on or before the rebalance
        cutoff. This is suitable for an India-market experimental dataset, but
        should be replaced with exchange/vendor filing dates for production.
        """
        if self.alpha_vantage_client is None:
            raise ValueError("alpha_vantage_client is required for Alpha Vantage fundamentals.")

        cutoff = as_of_date - timedelta(days=FILING_LAG_DAYS)
        try:
            payloads = self._get_alpha_payloads(ticker)
            overview = payloads["overview"]
            income_reports = self._alpha_reports(payloads["income"], cutoff)
            balance_reports = self._alpha_reports(payloads["balance"], cutoff)
            cash_reports = self._alpha_reports(payloads["cash"], cutoff)
        except Exception as exc:
            log.warning("Alpha Vantage fundamentals failed for %s: %s", ticker, exc)
            return None

        if not income_reports or not balance_reports or not cash_reports:
            return None

        income_by_period = {report.get("fiscalDateEnding"): report for report in income_reports}
        balance_by_period = {report.get("fiscalDateEnding"): report for report in balance_reports}
        cash_by_period = {report.get("fiscalDateEnding"): report for report in cash_reports}
        periods = [
            period for period in income_by_period
            if period in balance_by_period and period in cash_by_period
        ]
        if not periods:
            return None
        periods = sorted(periods, reverse=True)

        p0 = periods[0]
        p1 = periods[1] if len(periods) > 1 else None
        p2 = periods[2] if len(periods) > 2 else None
        latest_income = income_by_period[p0]
        latest_balance = balance_by_period[p0]
        latest_cash = cash_by_period[p0]
        prev_income = income_by_period[p1] if p1 else {}
        older_income = income_by_period[p2] if p2 else {}
        prev_cash = cash_by_period[p1] if p1 else {}
        older_cash = cash_by_period[p2] if p2 else {}

        sg = self._alpha_num
        rev_0 = sg(latest_income, "totalRevenue")
        rev_1 = sg(prev_income, "totalRevenue")
        rev_2 = sg(older_income, "totalRevenue")
        ni_0 = sg(latest_income, "netIncome")
        ni_1 = sg(prev_income, "netIncome")
        op_inc = sg(latest_income, "operatingIncome")
        gross = sg(latest_income, "grossProfit")
        interest = sg(latest_income, "interestExpense")
        ebitda = sg(latest_income, "ebitda")
        total_assets = sg(latest_balance, "totalAssets")
        total_debt = sg(latest_balance, "shortLongTermDebtTotal", "longTermDebt", "shortTermDebt")
        equity = sg(latest_balance, "totalShareholderEquity", "totalStockholderEquity")
        cash = sg(latest_balance, "cashAndCashEquivalentsAtCarryingValue", "cashAndShortTermInvestments")
        curr_assets = sg(latest_balance, "totalCurrentAssets")
        curr_liab = sg(latest_balance, "totalCurrentLiabilities")
        ocf = sg(latest_cash, "operatingCashflow")
        capex = sg(latest_cash, "capitalExpenditures")
        fcf = ocf - abs(capex) if pd.notna(ocf) and pd.notna(capex) else np.nan
        fcf_2 = np.nan
        if older_cash:
            ocf_2 = sg(older_cash, "operatingCashflow")
            capex_2 = sg(older_cash, "capitalExpenditures")
            fcf_2 = ocf_2 - abs(capex_2) if pd.notna(ocf_2) and pd.notna(capex_2) else np.nan

        def safe_div(a, b, default=np.nan):
            if pd.notna(a) and pd.notna(b) and b != 0:
                return a / b
            return default

        def cagr(v0, v_n, n_years):
            if pd.notna(v0) and pd.notna(v_n) and v_n > 0 and v0 > 0 and n_years > 0:
                return (v0 / v_n) ** (1 / n_years) - 1
            return np.nan

        roe = safe_div(ni_0, equity)
        roa = safe_div(ni_0, total_assets)
        roic = safe_div(op_inc * (1 - 0.25), (equity + total_debt - cash))
        operating_margin = safe_div(op_inc, rev_0)
        gross_margin = safe_div(gross, rev_0)
        fcf_conversion = safe_div(fcf, ni_0)
        ocf_ebitda = safe_div(ocf, ebitda)
        revenue_cagr = cagr(rev_0, rev_2, 2)
        revenue_accel = safe_div(rev_0 - rev_1, abs(rev_1)) - safe_div(rev_1 - rev_2, abs(rev_2))
        eps_growth = cagr(ni_0, ni_1, 1)
        fcf_growth = cagr(fcf, fcf_2, 2)
        debt_equity = safe_div(total_debt, equity)
        current_ratio = safe_div(curr_assets, curr_liab)
        net_debt = total_debt - cash if pd.notna(total_debt) and pd.notna(cash) else np.nan
        net_debt_ebitda = safe_div(net_debt, ebitda)
        interest_coverage = safe_div(op_inc, abs(interest))
        market_cap = sg(overview, "MarketCapitalization")
        pe = sg(overview, "PERatio")
        pb = sg(overview, "PriceToBookRatio")
        ev_to_ebitda = sg(overview, "EVToEBITDA")
        price_fcf = safe_div(market_cap, fcf)
        peg = sg(overview, "PEGRatio")
        sector = self._resolve_sector_with_metadata(ticker, overview.get("Sector"))

        return {
            "sector": sector,
            "market_cap": float(market_cap) if pd.notna(market_cap) else np.nan,
            "roe": roe,
            "roa": roa,
            "roic": roic,
            "operating_margin": operating_margin,
            "gross_margin": gross_margin,
            "fcf_conversion": fcf_conversion,
            "ocf_ebitda": ocf_ebitda,
            "revenue_cagr": revenue_cagr,
            "revenue_acceleration": revenue_accel,
            "eps_growth": eps_growth,
            "fcf_growth": fcf_growth,
            "debt_to_equity": debt_equity,
            "current_ratio": current_ratio,
            "net_debt_ebitda": net_debt_ebitda,
            "interest_coverage": interest_coverage,
            "pe_ratio": float(pe) if pd.notna(pe) else np.nan,
            "pb_ratio": float(pb) if pd.notna(pb) else np.nan,
            "ps_ratio": sg(overview, "PriceToSalesRatioTTM"),
            "ev_ebitda": ev_to_ebitda if pd.notna(ev_to_ebitda) else safe_div(market_cap + total_debt - cash, ebitda),
            "price_to_fcf": price_fcf,
            "peg_ratio": peg,
            "revenue_ttm": float(rev_0) if pd.notna(rev_0) else np.nan,
            "net_income_ttm": float(ni_0) if pd.notna(ni_0) else np.nan,
            "fcf_ttm": float(fcf) if pd.notna(fcf) else np.nan,
        }

    def _load_from_yfinance(self, ticker: str,
                             as_of_date: pd.Timestamp) -> Optional[dict]:
        """
        Fallback: use yfinance for fundamentals.

        NOTE: yfinance does NOT provide true point-in-time data.
        It returns the most recent values, not what was available on as_of_date.
        This is acceptable for the prototype but introduces small lookahead bias
        for recent rebalance dates. For production, use SEC EDGAR.
        """
        try:
            payload = self._get_yfinance_payload(ticker)
            info = payload.get("info", {})

            # Filter columns to only use statement dates available before as_of_date.
            def filter_cols(df):
                if df is None or df.empty:
                    return pd.DataFrame()
                cols = [
                    col for col in df.columns
                    if pd.notna(pd.to_datetime(col, errors="coerce"))
                    and pd.to_datetime(col, errors="coerce") <= as_of_date
                ]
                return df[cols] if cols else pd.DataFrame()

            annual_fin = filter_cols(payload.get("financials"))
            annual_bs = filter_cols(payload.get("balance_sheet"))
            annual_cf = filter_cols(payload.get("cashflow"))
            quarterly_fin = filter_cols(payload.get("quarterly_financials"))
            quarterly_bs = filter_cols(payload.get("quarterly_balance_sheet"))
            quarterly_cf = filter_cols(payload.get("quarterly_cashflow"))

            fin = annual_fin if not annual_fin.empty else quarterly_fin
            bs = annual_bs if not annual_bs.empty else quarterly_bs
            cf = annual_cf if not annual_cf.empty else quarterly_cf

            if fin.empty or bs.empty or cf.empty:
                return None

            return self._extract_metrics_from_yfinance(info, fin, bs, cf, ticker)

        except Exception as e:
            log.debug("yfinance error for %s: %s", ticker, e)
            return None

    @staticmethod
    def _safe_yfinance_frame(stock, attr_name: str) -> pd.DataFrame:
        """Fetch one yfinance statement table without raising crumb/auth failures."""
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                frame = getattr(stock, attr_name, pd.DataFrame())
            if frame is None or frame.empty:
                return pd.DataFrame()
            copied = frame.copy()
            copied.columns = pd.to_datetime(copied.columns, errors="coerce")
            copied = copied.loc[:, copied.columns.notna()]
            return copied.sort_index(axis=1, ascending=False)
        except Exception as exc:
            log.debug("yfinance %s fetch failed: %s", attr_name, exc)
            return pd.DataFrame()

    def _safe_yfinance_info(self, stock, ticker: str) -> dict:
        """Fetch yfinance info with fast_info fallback for valuation metadata."""
        info = {}
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                raw_info = stock.info or {}
            if isinstance(raw_info, dict):
                info.update(raw_info)
        except Exception as exc:
            log.debug("yfinance info fetch failed for %s: %s", ticker, exc)

        try:
            raw_fast_info = stock.fast_info or {}
            fast_info = dict(raw_fast_info.items()) if hasattr(raw_fast_info, "items") else {}
            if "marketCap" not in info and fast_info.get("market_cap") is not None:
                info["marketCap"] = fast_info.get("market_cap")
            if "currency" not in info and fast_info.get("currency"):
                info["currency"] = fast_info.get("currency")
        except Exception as exc:
            log.debug("yfinance fast_info fetch failed for %s: %s", ticker, exc)

        return info

    def _get_yfinance_payload(self, ticker: str) -> dict:
        """Cache yfinance metadata and statement tables once per ticker."""
        with self._yf_cache_lock:
            cached = self._yf_statement_cache.get(ticker)
        if cached is not None:
            return cached

        stock = yf.Ticker(ticker)
        info = self._safe_yfinance_info(stock, ticker)
        metadata = self.ticker_metadata.get(ticker, {})
        if metadata:
            info.setdefault("sector", metadata.get("sector"))
            info.setdefault("industry", metadata.get("industry"))
            info.setdefault("longName", metadata.get("company_name"))

        payload = {
            "info": info,
            "financials": self._safe_yfinance_frame(stock, "financials"),
            "balance_sheet": self._safe_yfinance_frame(stock, "balance_sheet"),
            "cashflow": self._safe_yfinance_frame(stock, "cashflow"),
            "quarterly_financials": self._safe_yfinance_frame(stock, "quarterly_financials"),
            "quarterly_balance_sheet": self._safe_yfinance_frame(stock, "quarterly_balance_sheet"),
            "quarterly_cashflow": self._safe_yfinance_frame(stock, "quarterly_cashflow"),
        }

        with self._yf_cache_lock:
            self._yf_statement_cache[ticker] = payload
            self._yf_info_cache[ticker] = info
        return payload

    @staticmethod
    def _safe_get(df: pd.DataFrame, *row_names, col_idx: int = 0,
                  default=np.nan) -> float:
        """Try multiple row name variants, return first match."""
        for name in row_names:
            try:
                if name in df.index and col_idx < len(df.columns):
                    val = df.loc[name].iloc[col_idx]
                    if pd.notna(val) and val != 0:
                        return float(val)
            except Exception:
                continue
        return default

    def _extract_metrics_from_yfinance(self, info: dict,
                                        fin: pd.DataFrame,
                                        bs: pd.DataFrame,
                                        cf: pd.DataFrame,
                                        ticker: str) -> Optional[dict]:
        """Extract and compute all required fundamental metrics from yfinance data."""
        sg = self._safe_get

        # ── Income Statement ──────────────────────────────────────────────
        rev_0 = sg(fin, "Total Revenue", col_idx=0)
        rev_1 = sg(fin, "Total Revenue", col_idx=1)
        rev_2 = sg(fin, "Total Revenue", col_idx=2)

        ni_0 = sg(fin, "Net Income", "Net Income From Continuing Operations", col_idx=0)
        ni_1 = sg(fin, "Net Income", "Net Income From Continuing Operations", col_idx=1)

        op_inc = sg(fin, "Operating Income", "EBIT", col_idx=0)
        gross = sg(fin, "Gross Profit", col_idx=0)
        interest = sg(fin, "Interest Expense", col_idx=0)
        ebitda = sg(fin, "EBITDA", "Normalized EBITDA", col_idx=0)

        # ── Balance Sheet ─────────────────────────────────────────────────
        total_assets = sg(bs, "Total Assets", col_idx=0)
        total_debt = sg(bs, "Total Debt", "Long Term Debt", col_idx=0)
        equity = sg(bs, "Stockholders Equity", "Total Stockholders Equity",
                    "Common Stock Equity", col_idx=0)
        cash = sg(bs, "Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments", col_idx=0)
        curr_assets = sg(bs, "Current Assets", col_idx=0)
        curr_liab = sg(bs, "Current Liabilities", col_idx=0)

        # ── Cash Flow ─────────────────────────────────────────────────────
        ocf = sg(cf, "Operating Cash Flow", "Cash Flow From Continuing Operating Activities", col_idx=0)
        capex = sg(cf, "Capital Expenditure", "Purchase Of PPE", col_idx=0)
        fcf = ocf - abs(capex) if pd.notna(ocf) and pd.notna(capex) else np.nan

        fcf_1 = (sg(cf, "Operating Cash Flow", col_idx=1) -
                 abs(sg(cf, "Capital Expenditure", col_idx=1)))
        fcf_2 = (sg(cf, "Operating Cash Flow", col_idx=2) -
                 abs(sg(cf, "Capital Expenditure", col_idx=2)))

        # ── Compute Ratios ────────────────────────────────────────────────
        def safe_div(a, b, default=np.nan):
            if pd.notna(a) and pd.notna(b) and b != 0:
                return a / b
            return default

        tax_rate = 0.25 if str(self.market).upper() == "IN" else 0.21
        roe = safe_div(ni_0, equity)
        roa = safe_div(ni_0, total_assets)
        roic = safe_div(op_inc * (1 - tax_rate), (equity + total_debt - cash))  # NOPAT / IC

        operating_margin = safe_div(op_inc, rev_0)
        gross_margin = safe_div(gross, rev_0)
        fcf_conversion = safe_div(fcf, ni_0)
        ocf_ebitda = safe_div(ocf, ebitda)

        # Growth (CAGR over available years)
        def cagr(v0, v_n, n_years):
            if pd.notna(v0) and pd.notna(v_n) and v_n > 0 and v0 > 0 and n_years > 0:
                return (v0 / v_n) ** (1 / n_years) - 1
            return np.nan

        revenue_cagr = cagr(rev_0, rev_2, 2)
        revenue_accel = safe_div(rev_0 - rev_1, abs(rev_1)) - safe_div(rev_1 - rev_2, abs(rev_2))

        eps_growth = cagr(ni_0, ni_1, 1)  # YoY
        fcf_growth = cagr(fcf, fcf_2, 2) if pd.notna(fcf) and pd.notna(fcf_2) else np.nan

        # Safety
        debt_equity = safe_div(total_debt, equity)
        current_ratio = safe_div(curr_assets, curr_liab)
        net_debt = (total_debt - cash) if pd.notna(total_debt) and pd.notna(cash) else np.nan
        net_debt_ebitda = safe_div(net_debt, ebitda)
        interest_coverage = safe_div(op_inc, abs(interest))

        # Valuation
        def info_num(*keys):
            for key in keys:
                value = info.get(key)
                try:
                    parsed = float(value)
                except (TypeError, ValueError):
                    continue
                if pd.notna(parsed):
                    return parsed
            return np.nan

        mkt_cap = info_num("marketCap", "market_cap")
        pe = info_num("trailingPE", "trailingPe", "forwardPE")
        pb = info_num("priceToBook", "price_to_book")
        ps = info_num("priceToSalesTrailing12Months", "price_to_sales_trailing_12_months")
        ev = mkt_cap + (total_debt if pd.notna(total_debt) else 0) - (cash if pd.notna(cash) else 0)
        price_fcf = safe_div(mkt_cap, fcf) if pd.notna(fcf) else np.nan
        ev_ebitda = safe_div(ev, ebitda)
        peg = safe_div(pe, (eps_growth * 100)) if pd.notna(eps_growth) and eps_growth > 0 else np.nan

        # ── Sector from yfinance ──────────────────────────────────────────
        sector = self._resolve_sector_with_metadata(ticker, info.get("sector"))

        return {
            # Identity
            "sector": sector,
            "market_cap": float(mkt_cap) if pd.notna(mkt_cap) else np.nan,
            # Quality
            "roe": roe,
            "roa": roa,
            "roic": roic,
            "operating_margin": operating_margin,
            "gross_margin": gross_margin,
            "fcf_conversion": fcf_conversion,
            "ocf_ebitda": ocf_ebitda,
            # Growth
            "revenue_cagr": revenue_cagr,
            "revenue_acceleration": revenue_accel,
            "eps_growth": eps_growth,
            "fcf_growth": fcf_growth,
            # Safety
            "debt_to_equity": debt_equity,
            "current_ratio": current_ratio,
            "net_debt_ebitda": net_debt_ebitda,
            "interest_coverage": interest_coverage,
            # Valuation
            "pe_ratio": float(pe) if pd.notna(pe) else np.nan,
            "pb_ratio": float(pb) if pd.notna(pb) else np.nan,
            "ps_ratio": float(ps) if pd.notna(ps) else np.nan,
            "ev_ebitda": ev_ebitda,
            "price_to_fcf": price_fcf,
            "peg_ratio": peg,
            # Raw values (for debugging and feature engineering)
            "revenue_ttm": float(rev_0) if pd.notna(rev_0) else np.nan,
            "net_income_ttm": float(ni_0) if pd.notna(ni_0) else np.nan,
            "fcf_ttm": float(fcf) if pd.notna(fcf) else np.nan,
        }

    def _extract_metrics_from_statements(self, bs, is_, cf,
                                          ticker: str) -> Optional[dict]:
        """Deprecated placeholder kept for compatibility with older call sites."""
        return self._load_from_yfinance(ticker, pd.Timestamp.now())


# =============================================================================
# STEP 3 — ALPHA FACTOR BUILDER
# =============================================================================

def build_alpha_factors(row: dict) -> dict:
    """
    Compute composite alpha factors from raw fundamental metrics.
    These are the features that go into XGBoost LambdaMART.
    NaN propagation is intentional — XGBoost handles NaN natively.
    """
    def s(key):
        v = row.get(key, np.nan)
        return float(v) if pd.notna(v) else np.nan

    def safe_mul(*vals):
        if any(np.isnan(v) for v in vals):
            return np.nan
        return np.prod(vals)

    def safe_div(a, b):
        if np.isnan(a) or np.isnan(b) or b == 0:
            return np.nan
        return a / b

    # ── Raw features (direct pass-through) ───────────────────────────────
    raw = {
        "roe":                s("roe"),
        "roa":                s("roa"),
        "roic":               s("roic"),
        "operating_margin":   s("operating_margin"),
        "gross_margin":       s("gross_margin"),
        "fcf_conversion":     s("fcf_conversion"),
        "ocf_ebitda":         s("ocf_ebitda"),
        "revenue_cagr":       s("revenue_cagr"),
        "revenue_accel":      s("revenue_acceleration"),
        "eps_growth":         s("eps_growth"),
        "fcf_growth":         s("fcf_growth"),
        "debt_to_equity":     s("debt_to_equity"),
        "current_ratio":      s("current_ratio"),
        "net_debt_ebitda":    s("net_debt_ebitda"),
        "interest_coverage":  s("interest_coverage"),
        "pe_ratio":           s("pe_ratio"),
        "pb_ratio":           s("pb_ratio"),
        "ev_ebitda":          s("ev_ebitda"),
        "price_to_fcf":       s("price_to_fcf"),
        "peg_ratio":          s("peg_ratio"),
        "total_asset_growth": s("total_asset_growth"),
        "capex_intensity":    s("capex_intensity"),
        "accruals":           s("accruals"),
        "shares_outstanding_change": s("shares_outstanding_change"),
        "dividend_yield":     s("dividend_yield"),
        "buyback_yield":      s("buyback_yield"),
        "piotroski_f_score":  s("piotroski_f_score"),
        "altman_z":           s("altman_z"),
    }

    # ── Composite alpha factors ───────────────────────────────────────────
    alpha = {
        # Quality × Growth × FCF reality check
        "alpha_quality_growth":       safe_mul(s("roe"), s("fcf_conversion"),
                                               max(s("revenue_cagr"), -1)),

        # Earnings quality: are profits backed by real cash?
        "alpha_earnings_quality":     safe_mul(s("fcf_conversion"), s("ocf_ebitda")),

        # Growth efficiency: growing without excessive leverage
        "alpha_efficient_growth":     safe_div(s("revenue_cagr"),
                                               max(s("debt_to_equity"), 0.01)),

        # Quality business at a reasonable price
        "alpha_value_quality":        safe_div(s("roe"), max(s("peg_ratio"), 0.01)),

        # Balance sheet resilience
        "alpha_balance_sheet":        safe_div(
            safe_mul(s("current_ratio"), max(s("interest_coverage"), 0)),
            max(s("net_debt_ebitda"), 0.01)
        ),

        # FCF yield adjusted for growth momentum
        "alpha_fcf_momentum":         safe_div(
            1.0, max(s("price_to_fcf"), 0.01)
        ) * (1 + max(s("revenue_acceleration"), 0)),

        # Capital efficiency: ROIC vs. leverage cost
        "alpha_roic_spread":          safe_div(s("roic"), max(s("debt_to_equity"), 0.1)),

        # Profitability ladder: quality of the entire P&L
        "alpha_margin_quality":       safe_mul(s("gross_margin"), s("operating_margin")),
    }

    return {**raw, **alpha}


def build_pit_fundamental_features(row: dict | None) -> dict:
    """Build factors while preserving already-normalized canonical columns.

    India history may be stored either as raw statement-derived metrics (for
    example ``revenue_acceleration``) or as a previously normalized factor row
    (``revenue_accel`` and ``alpha_*``). Recomputing the latter from absent raw
    inputs would replace valid values with NaN, so explicit canonical values
    take precedence after deterministic derivation.
    """

    source = row or {}
    factors = build_alpha_factors(source)
    for feature in RAW_FACTOR_FEATURES:
        if feature == "market_cap" or feature not in source:
            continue
        value = pd.to_numeric(pd.Series([source.get(feature)]), errors="coerce").iloc[0]
        if pd.notna(value):
            factors[feature] = float(value)
    return factors


# =============================================================================
# STEP 4 — LABEL BUILDER
# =============================================================================

def build_labels(ticker: str, sector: str, rebalance_date: pd.Timestamp,
                 price_loader: PriceLoader, market: str) -> dict:
    """
    Compute forward return labels for LambdaMART training.

    Labels:
      label_6m_excess    : stock 6M return minus sector ETF 6M return
      label_12m_excess   : stock 12M return minus sector ETF 12M return
      label_outperform   : 1 if 12M excess return > 0, else 0
      label_drawdown_bkt : bucket 0-3 based on max drawdown severity
      label_raw_12m      : raw 12M stock return (for diagnostics)
    """
    bench_map = US_SECTOR_ETFS if market == "US" else IN_SECTOR_ETFS
    etf = bench_map.get(sector, bench_map["Unknown"])

    ret_6m  = price_loader.get_forward_return(ticker, rebalance_date, FORWARD_6M_DAYS)
    ret_12m = price_loader.get_forward_return(ticker, rebalance_date, FORWARD_12M_DAYS)
    bret_6m = price_loader.get_benchmark_return(etf, rebalance_date, FORWARD_6M_DAYS)
    bret_12m = price_loader.get_benchmark_return(etf, rebalance_date, FORWARD_12M_DAYS)
    mdd     = price_loader.get_max_drawdown(ticker, rebalance_date, FORWARD_12M_DAYS)

    excess_6m  = (ret_6m  - bret_6m)  if pd.notna(ret_6m)  and pd.notna(bret_6m)  else np.nan
    excess_12m = (ret_12m - bret_12m) if pd.notna(ret_12m) and pd.notna(bret_12m) else np.nan

    outperform = int(excess_12m > 0) if pd.notna(excess_12m) else np.nan

    # Drawdown buckets: 0=mild(<10%), 1=moderate(10-20%), 2=severe(20-35%), 3=crash(>35%)
    if pd.notna(mdd):
        mdd_abs = abs(mdd)
        if mdd_abs < 0.10:
            dd_bucket = 0
        elif mdd_abs < 0.20:
            dd_bucket = 1
        elif mdd_abs < 0.35:
            dd_bucket = 2
        else:
            dd_bucket = 3
    else:
        dd_bucket = np.nan

    return {
        "label_6m_excess":    excess_6m,
        "label_12m_excess":   excess_12m,
        "label_outperform":   outperform,
        "label_drawdown_bkt": dd_bucket,
        "label_raw_12m":      ret_12m,
        "benchmark_etf":      etf,
    }


def build_fixed_benchmark_labels(
    ticker: str,
    rebalance_date: pd.Timestamp,
    price_store: BhavcopyPriceStore,
    benchmark_store: BenchmarkStore,
) -> dict:
    """Build India labels from bhavcopy prices against one fixed benchmark."""
    ret_6m, stock_start_6m, stock_end_6m = price_store.forward_return(
        ticker,
        rebalance_date,
        FORWARD_6M_DAYS,
    )
    ret_12m, stock_start_12m, stock_end_12m = price_store.forward_return(
        ticker,
        rebalance_date,
        FORWARD_12M_DAYS,
    )
    bret_6m, bench_start_6m, bench_end_6m = benchmark_store.forward_return(
        rebalance_date,
        FORWARD_6M_DAYS,
    )
    bret_12m, bench_start_12m, bench_end_12m = benchmark_store.forward_return(
        rebalance_date,
        FORWARD_12M_DAYS,
    )

    excess_6m = (ret_6m - bret_6m) if pd.notna(ret_6m) and pd.notna(bret_6m) else np.nan
    excess_12m = (ret_12m - bret_12m) if pd.notna(ret_12m) and pd.notna(bret_12m) else np.nan
    outperform = int(excess_12m > 0) if pd.notna(excess_12m) else np.nan

    return {
        "label_6m_excess": excess_6m,
        "label_12m_excess": excess_12m,
        "label_outperform": outperform,
        "label_drawdown_bkt": np.nan,
        "label_raw_12m": ret_12m,
        "benchmark_etf": benchmark_store.benchmark_name,
        "benchmark_name": benchmark_store.benchmark_name,
        "stock_label_6m_start_date": stock_start_6m,
        "stock_label_6m_end_date": stock_end_6m,
        "stock_label_12m_start_date": stock_start_12m,
        "stock_label_12m_end_date": stock_end_12m,
        "benchmark_label_6m_start_date": bench_start_6m,
        "benchmark_label_6m_end_date": bench_end_6m,
        "benchmark_label_12m_start_date": bench_start_12m,
        "benchmark_label_12m_end_date": bench_end_12m,
    }


def add_label_variants(df: pd.DataFrame) -> pd.DataFrame:
    """Add blended and sector-demeaned label variants for experiments."""
    enriched = df.copy()
    enriched["label_blended_6m12m_excess"] = (
        0.6 * enriched["label_6m_excess"] + 0.4 * enriched["label_12m_excess"]
    )

    group_cols = ["rebalance_date", "sector"]
    for label_col in (
        "label_6m_excess",
        "label_12m_excess",
        "label_blended_6m12m_excess",
    ):
        demeaned_col = f"{label_col}_sector_demeaned"
        sector_mean = enriched.groupby(group_cols, sort=False)[label_col].transform("mean")
        enriched[demeaned_col] = enriched[label_col] - sector_mean
    return enriched


def _available_factor_features(df: pd.DataFrame) -> list[str]:
    """Return base factor columns that should receive sector-relative versions."""
    candidates = (*RAW_FACTOR_FEATURES, *INDIA_PRICE_SECTOR_FEATURES)
    return [feature for feature in candidates if feature in df.columns]


def _robust_group_zscore(values: pd.Series) -> pd.Series:
    numeric = values.astype(float)
    median = numeric.median()
    mad = (numeric - median).abs().median()
    denom = mad * 1.4826
    centered = numeric - median
    if pd.isna(denom) or denom == 0:
        return centered.where(numeric.isna(), 0.0)
    return centered / denom


def add_sector_relative_features(
    df: pd.DataFrame,
    min_peers: int = MIN_SECTOR_RELATIVE_PEERS,
) -> pd.DataFrame:
    """
    Add point-in-time sector-relative percentiles and robust z-scores.

    Features are computed only within each rebalance-date/market/sector group.
    Small peer groups are left as NaN to avoid unstable rankings.
    """
    enriched = df.copy()
    group_cols = ["rebalance_date", "market", "sector"]
    factor_features = _available_factor_features(enriched)
    if not factor_features:
        return enriched

    derived_columns: dict[str, pd.Series] = {}
    grouped = list(enriched.groupby(group_cols, sort=False))
    for feature in factor_features:
        percentile_col = f"{feature}_sector_percentile"
        zscore_col = f"{feature}_sector_zscore"
        percentile_values = pd.Series(np.nan, index=enriched.index, dtype=float)
        zscore_values = pd.Series(np.nan, index=enriched.index, dtype=float)

        ascending = feature not in LOWER_IS_BETTER_SECTOR_FEATURES
        for _, group in grouped:
            valid = group[feature].dropna()
            if len(valid) < min_peers:
                continue
            idx = group.index
            percentile_values.loc[idx] = group[feature].rank(
                method="average",
                pct=True,
                ascending=ascending,
            )
            zscore = _robust_group_zscore(group[feature])
            if feature in LOWER_IS_BETTER_SECTOR_FEATURES:
                zscore = -zscore
            zscore_values.loc[idx] = zscore
        derived_columns[percentile_col] = percentile_values
        derived_columns[zscore_col] = zscore_values
    return pd.concat([enriched, pd.DataFrame(derived_columns, index=enriched.index)], axis=1)


def _download_close_prices(tickers: list[str], start: str, end: str) -> pd.DataFrame:
    """Download adjusted close prices and return an empty frame on failure."""
    try:
        raw = yf.download(tickers, start=start, end=end, auto_adjust=True, progress=False)
    except Exception as exc:
        log.warning("Regime yfinance download failed: %s", exc)
        return pd.DataFrame()

    if raw.empty:
        return pd.DataFrame()
    if isinstance(raw.columns, pd.MultiIndex):
        close = raw["Close"]
    else:
        close = raw[["Close"]].rename(columns={"Close": tickers[0]})
    close.index = pd.to_datetime(close.index)
    return close.sort_index()


def _download_fred_series(series_id: str, start: str, end: str) -> pd.Series:
    """Download a FRED series with pandas only; return empty series on failure."""
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    try:
        frame = pd.read_csv(url)
    except Exception as exc:
        log.warning("FRED download failed for %s: %s", series_id, exc)
        return pd.Series(dtype=float)

    if "observation_date" not in frame.columns or series_id not in frame.columns:
        log.warning("FRED response for %s did not contain expected columns.", series_id)
        return pd.Series(dtype=float)

    frame["observation_date"] = pd.to_datetime(frame["observation_date"], errors="coerce")
    values = pd.to_numeric(frame[series_id].replace(".", np.nan), errors="coerce")
    series = pd.Series(values.to_numpy(dtype=float), index=frame["observation_date"])
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    return series[(series.index >= start_ts) & (series.index <= end_ts)].dropna().sort_index()


def _latest_on_or_before(series: pd.Series, date: pd.Timestamp) -> float:
    values = series.dropna().sort_index()
    if values.empty:
        return np.nan
    values = values[values.index <= date]
    return float(values.iloc[-1]) if not values.empty else np.nan


def _return_over_observations(series: pd.Series, date: pd.Timestamp, observations: int) -> float:
    values = series.dropna().sort_index()
    if values.empty:
        return np.nan
    values = values[values.index <= date]
    if len(values) <= observations:
        return np.nan
    start_value = float(values.iloc[-observations - 1])
    end_value = float(values.iloc[-1])
    if start_value <= 0:
        return np.nan
    return (end_value / start_value) - 1.0


def _price_to_moving_average(series: pd.Series, date: pd.Timestamp, observations: int) -> float:
    values = series.dropna().sort_index()
    if values.empty:
        return np.nan
    values = values[values.index <= date]
    if len(values) < observations:
        return np.nan
    moving_average = float(values.tail(observations).mean())
    latest = float(values.iloc[-1])
    if moving_average <= 0:
        return np.nan
    return (latest / moving_average) - 1.0


def _change_since_date(series: pd.Series, date: pd.Timestamp, prior_date: pd.Timestamp) -> float:
    latest = _latest_on_or_before(series, date)
    prior = _latest_on_or_before(series, prior_date)
    if pd.isna(latest) or pd.isna(prior):
        return np.nan
    return latest - prior


def add_regime_features(df: pd.DataFrame, start: str, end: str) -> pd.DataFrame:
    """Append market-regime features to every row by rebalance date."""
    enriched = df.copy()
    if enriched.empty:
        return enriched

    regime = build_regime_feature_frame(
        pd.to_datetime(enriched["rebalance_date"]).dropna().unique(),
        start=start,
        end=end,
    )
    return enriched.merge(regime, on="rebalance_date", how="left")


def build_regime_feature_frame(rebalance_dates: list | np.ndarray, start: str, end: str) -> pd.DataFrame:
    """Build one regime-feature row per rebalance date."""
    if len(rebalance_dates) == 0:
        return pd.DataFrame()

    buffered_start = (pd.Timestamp(start) - pd.Timedelta(days=500)).date().isoformat()
    buffered_end = (pd.Timestamp(end) + pd.Timedelta(days=10)).date().isoformat()

    close = _download_close_prices(["SPY", "^VIX"], buffered_start, buffered_end)
    fred = {
        name: _download_fred_series(series_id, buffered_start, buffered_end)
        for series_id, name in REGIME_FRED_SERIES.items()
    }

    spy = close["SPY"] if "SPY" in close.columns else pd.Series(dtype=float)
    vix = close["^VIX"] if "^VIX" in close.columns else pd.Series(dtype=float)
    dgs10 = fred.get("dgs10", pd.Series(dtype=float))
    dgs2 = fred.get("dgs2", pd.Series(dtype=float))
    fed_funds = fred.get("fed_funds", pd.Series(dtype=float))

    rows = []
    for rdate in sorted(pd.to_datetime(rebalance_dates).dropna().unique()):
        date = pd.Timestamp(rdate)
        rows.append(
            {
                "rebalance_date": date,
                "regime_spy_3m_return": _return_over_observations(spy, date, 63),
                "regime_spy_12m_return": _return_over_observations(spy, date, 252),
                "regime_spy_price_to_200dma": _price_to_moving_average(spy, date, 200),
                "regime_vix_level": _latest_on_or_before(vix, date),
                "regime_vix_3m_change": _change_since_date(
                    vix,
                    date,
                    date - pd.Timedelta(days=92),
                ),
                "regime_yield_curve_10y2y": (
                    _latest_on_or_before(dgs10, date) - _latest_on_or_before(dgs2, date)
                ),
                "regime_fed_funds_rate": _latest_on_or_before(fed_funds, date),
                "regime_fed_funds_12m_change": _change_since_date(
                    fed_funds,
                    date,
                    date - pd.DateOffset(months=12),
                ),
            }
        )

    return pd.DataFrame(rows)


def _prepare_checkpoint_dir(output_path: str) -> str:
    """Create a clean checkpoint directory next to the target parquet."""
    output = os.path.abspath(output_path)
    checkpoint_dir = os.path.join(os.path.dirname(output), CHECKPOINT_DIRNAME, os.path.splitext(os.path.basename(output))[0])
    if os.path.exists(checkpoint_dir):
        shutil.rmtree(checkpoint_dir)
    os.makedirs(checkpoint_dir, exist_ok=True)
    return checkpoint_dir


def _write_checkpoint(frame: pd.DataFrame, checkpoint_dir: str, rdate: pd.Timestamp) -> str:
    """Write one rebalance-date chunk to disk and return its path."""
    date_key = pd.Timestamp(rdate).strftime("%Y%m%d")
    path = os.path.join(checkpoint_dir, f"rebalance_{date_key}.parquet")
    frame.to_parquet(path, index=False)
    return path


def _stream_enriched_checkpoints_to_parquet(
    raw_checkpoint_paths: list[str],
    output_path: str,
    start: str,
    end: str,
    include_regime_features: bool,
) -> pd.DataFrame:
    """
    Enrich raw checkpoints one at a time and stream them into the final parquet.

    The returned DataFrame preserves the historical build_dataset API for later
    post-processing, but the expensive row-generation phase no longer keeps all
    raw rows in memory.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    if include_regime_features:
        rebalance_dates = []
        for path in raw_checkpoint_paths:
            frame = pd.read_parquet(path, columns=["rebalance_date"])
            rebalance_dates.extend(frame["rebalance_date"].dropna().unique())
        regime = build_regime_feature_frame(rebalance_dates, start=start, end=end)
    else:
        regime = pd.DataFrame()

    writer = None
    enriched_chunks = []
    try:
        for raw_path in raw_checkpoint_paths:
            chunk = pd.read_parquet(raw_path)
            chunk = add_label_variants(chunk)
            chunk = add_sector_relative_features(chunk)
            if include_regime_features:
                chunk = chunk.merge(regime, on="rebalance_date", how="left")
            chunk = chunk.sort_values(["rebalance_date", "ticker"]).reset_index(drop=True)

            table = pa.Table.from_pandas(chunk, preserve_index=False)
            if writer is None:
                writer = pq.ParquetWriter(output_path, table.schema)
            writer.write_table(table)
            enriched_chunks.append(chunk)
            del table
            gc.collect()
    finally:
        if writer is not None:
            writer.close()

    if not enriched_chunks:
        return pd.DataFrame()
    return pd.concat(enriched_chunks, ignore_index=True)


def enrich_lambdamart_dataset(
    df: pd.DataFrame,
    start: str,
    end: str,
    include_regime_features: bool = True,
) -> pd.DataFrame:
    """Apply post-row feature and label enrichments before saving the dataset."""
    enriched = add_label_variants(df)
    enriched = add_sector_relative_features(enriched)
    if include_regime_features:
        enriched = add_regime_features(enriched, start=start, end=end)
    return enriched


# =============================================================================
# STEP 5 — REBALANCE DATE GENERATOR
# =============================================================================

def get_rebalance_dates(start: str, end: str, months: list) -> list:
    """
    Generate quarterly/semi-annual rebalance dates between start and end.
    Dates are set to the last business day of each rebalance month.
    """
    dates = []
    start_dt = datetime.strptime(start, "%Y-%m-%d")
    end_dt = datetime.strptime(end, "%Y-%m-%d")
    current = start_dt.replace(day=1)
    while current <= end_dt:
        if current.month in months:
            # Last day of the month
            if current.month == 12:
                last_day = current.replace(day=31)
            else:
                last_day = (current.replace(month=current.month + 1, day=1)
                            - timedelta(days=1))
            if start_dt <= last_day <= end_dt:
                dates.append(pd.Timestamp(last_day))
        current = (current.replace(day=1) + timedelta(days=32)).replace(day=1)
    return sorted(set(dates))


# =============================================================================
# STEP 6 — MAIN DATASET BUILDER
# =============================================================================

def build_dataset(market: str, tickers: list, start: str, end: str,
                  sector_etfs: dict, rebalance_months: list,
                  output_path: str,
                  include_regime_features: bool = True,
                  price_provider: str = "yfinance",
                  fundamental_provider: str = "auto",
                  alpha_vantage_client: AlphaVantageClient | None = None,
                  workers: int = DEFAULT_WORKERS,
                  ticker_metadata: Optional[dict[str, dict]] = None,
                  ownership_store_path: str | None = None) -> pd.DataFrame:
    """
    Main dataset construction loop.

    For each (rebalance_date, ticker):
      1. Load fundamental metrics available as-of that date
      2. Compute alpha factors
      3. Compute forward return labels
      4. Assemble into a row
    """
    log.info("=" * 70)
    log.info("Building dataset: market=%s | tickers=%d | %s -> %s",
             market, len(tickers), start, end)
    log.info("=" * 70)

    # Load all prices upfront
    price_loader = PriceLoader(
        tickers,
        sector_etfs,
        start,
        end,
        provider=price_provider,
        alpha_vantage_client=alpha_vantage_client,
        workers=workers,
    )
    price_loader.load()
    tickers = price_loader.get_available_tickers()
    if not tickers:
        log.warning("No tickers with usable price history were found for %s.", market)
        return pd.DataFrame()

    # Initialize fundamental loader
    fund_loader = SECFundamentalLoader(
        use_secfsds=True,
        market=market,
        provider=fundamental_provider,
        alpha_vantage_client=alpha_vantage_client,
        ticker_metadata=ticker_metadata,
        price_loader=price_loader,
    )

    # Generate rebalance schedule
    rebalance_dates = get_rebalance_dates(start, end, rebalance_months)
    log.info("Rebalance dates: %d periods (%s -> %s)",
             len(rebalance_dates), rebalance_dates[0].date(), rebalance_dates[-1].date())

    checkpoint_dir = _prepare_checkpoint_dir(output_path)
    raw_checkpoint_paths = []
    total_combinations = len(rebalance_dates) * len(tickers)
    processed = 0
    skipped_no_data = 0
    skipped_no_labels = 0
    rows_assembled = 0
    worker_count = max(1, int(workers or 1))
    ticker_metadata = ticker_metadata or {}
    ownership_store = OwnershipStore(ownership_store_path) if ownership_store_path else None

    def assemble_row(ticker: str, rdate: pd.Timestamp) -> tuple[Optional[dict], str]:
        """Build one row and return a skip reason when it cannot be used."""
        try:
            fund = fund_loader.get_filing_fundamentals(ticker, rdate)
            if fund is None:
                return None, "no_data"

            sector = fund.get("sector") or ticker_metadata.get(ticker, {}).get("sector")
            sector = resolve_market_sector(market, ticker, sector)

            alpha = build_alpha_factors(fund)
            price_features = price_loader.get_trailing_feature_snapshot(ticker, rdate)
            labels = build_labels(ticker, sector, rdate, price_loader, market)
            if pd.isna(labels["label_12m_excess"]):
                return None, "no_labels"

            meta = ticker_metadata.get(ticker, {})
            ownership_features = (
                build_ownership_model_features(ownership_store, ticker, rdate)
                if ownership_store is not None
                else {}
            )
            row = {
                # Identity
                "rebalance_date": rdate,
                "ticker":         ticker,
                "market":         market,
                "sector":         sector,
                "market_cap":     fund.get("market_cap", np.nan),
                "company_name":   meta.get("company_name", ""),
                "exchange":       meta.get("exchange", "NSE" if market == "IN" else ""),
                "country":        meta.get("country", "India" if market == "IN" else "United States"),
                "currency":       meta.get("currency", "INR" if market == "IN" else "USD"),
                "index_membership": meta.get("index_membership", ""),
                "industry":       meta.get("industry", ""),
                "source_sector":  meta.get("source_sector", ""),
                "isin":           meta.get("isin", ""),
                "nse_symbol":     meta.get("nse_symbol", ""),
                "fundamental_period_end": fund.get("fundamental_period_end", pd.NaT),
                "fundamental_available_at": fund.get("fundamental_available_at", pd.NaT),
                "price_as_of_date": fund.get("price_as_of_date", pd.NaT),
                "price_feature_as_of_date": price_features.as_of_date,
                "membership_effective_from": fund.get("membership_effective_from", pd.NaT),
                "membership_effective_to": fund.get("membership_effective_to", pd.NaT),
                "membership_available_at": fund.get("membership_available_at", pd.NaT),
                "sector_as_of_date": fund.get("sector_as_of_date", pd.NaT),
                "sector_available_at": fund.get("sector_available_at", pd.NaT),

                # LambdaMART group keys
                "query_id":            rdate.strftime("%Y%m%d"),
                "query_id_mkt":        f"{rdate.strftime('%Y%m%d')}_{market}",
                "query_id_sector":     f"{rdate.strftime('%Y%m%d')}_{market}_{sector}",

                # All alpha features
                **alpha,

                # Cross-market price, volatility, and liquidity features
                **price_features.features,

                # Experimental Phase-5 ownership features (only when a PIT store is supplied)
                **ownership_features,

                # Labels
                **labels,
            }
            return row, ""
        except Exception as exc:
            log.warning("Failed to assemble row for %s on %s: %s", ticker, rdate.date(), exc)
            return None, "no_data"

    for rdate in rebalance_dates:
        date_str = rdate.strftime("%Y-%m-%d")
        log.info("Processing rebalance date: %s ...", date_str)
        rows_for_date = []

        if worker_count == 1:
            iterator = ((ticker, assemble_row(ticker, rdate)) for ticker in tickers)
        else:
            executor = ThreadPoolExecutor(max_workers=worker_count)
            futures = {executor.submit(assemble_row, ticker, rdate): ticker for ticker in tickers}
            iterator = ((futures[future], future.result()) for future in as_completed(futures))

        try:
            for ticker, (row, skip_reason) in iterator:
                processed += 1
                if processed % 50 == 0:
                    pct = processed / total_combinations * 100
                    log.info("  Progress: %d/%d (%.1f%%)", processed, total_combinations, pct)

                if row is not None:
                    rows_for_date.append(row)
                elif skip_reason == "no_data":
                    skipped_no_data += 1
                elif skip_reason == "no_labels":
                    skipped_no_labels += 1
        finally:
            if worker_count > 1:
                executor.shutdown(wait=True, cancel_futures=False)

        if rows_for_date:
            checkpoint_df = pd.DataFrame(rows_for_date)
            checkpoint_path = _write_checkpoint(checkpoint_df, checkpoint_dir, rdate)
            raw_checkpoint_paths.append(checkpoint_path)
            rows_assembled += len(checkpoint_df)
            log.info(
                "  Checkpoint saved: %s (%d rows)",
                checkpoint_path,
                len(checkpoint_df),
            )
            rows_for_date.clear()
            del checkpoint_df
            gc.collect()
        else:
            log.warning("  No rows assembled for %s; no checkpoint written.", date_str)
        gc.collect()

    log.info("-" * 50)
    log.info("Dataset build complete.")
    log.info("  Total combinations:  %d", total_combinations)
    log.info("  Rows assembled:      %d", rows_assembled)
    log.info("  Skipped (no data):   %d", skipped_no_data)
    log.info("  Skipped (no labels): %d", skipped_no_labels)

    if not raw_checkpoint_paths:
        log.warning("No rows were produced! Check ticker list and date range.")
        return pd.DataFrame()

    price_loader.release_price_memory()

    df = _stream_enriched_checkpoints_to_parquet(
        raw_checkpoint_paths=raw_checkpoint_paths,
        output_path=output_path,
        start=start,
        end=end,
        include_regime_features=include_regime_features and market == "US",
    )
    log.info("Dataset enrichment complete. Columns: %d", len(df.columns))
    log.info("Saved: %s  (%d rows, %d cols)", output_path, len(df), len(df.columns))

    # ── Save build report ─────────────────────────────────────────────────
    report_path = output_path.replace(".parquet", "_report.json")
    _save_build_report(df, market, start, end, report_path)

    return df


def _rebalance_months_for_mode(mode: str) -> list[int]:
    key = str(mode or "semiannual").lower()
    if key not in INDIA_REBALANCE_MODE_MONTHS:
        raise ValueError(
            f"Unsupported India rebalance mode: {mode}. "
            f"Use one of {', '.join(sorted(INDIA_REBALANCE_MODE_MONTHS))}."
        )
    return INDIA_REBALANCE_MODE_MONTHS[key]


def _walk_forward_gate_fold_count(df: pd.DataFrame) -> int:
    try:
        from investment_research.models.fundamental.train_lambdamart_walk_forward import (
            build_walk_forward_folds,
            unique_query_periods,
        )

        periods = unique_query_periods(df, query_col="query_id", date_col="rebalance_date")
        folds = build_walk_forward_folds(
            periods,
            query_col="query_id",
            min_train_queries=16,
            val_queries=4,
            test_queries=4,
            step_queries=4,
        )
        return len(folds)
    except Exception:
        return 0


def _save_india_bhavcopy_build_report(
    df: pd.DataFrame,
    start: str,
    end: str,
    path: str,
    context: dict,
    unknown_sector_threshold: float = 0.02,
) -> None:
    """Save India bhavcopy report with explicit readiness gates."""
    query_sizes = df.groupby("query_id").size() if "query_id" in df.columns else pd.Series(dtype=int)
    label_cols = [column for column in df.columns if column.startswith("label_")]
    feature_cols = [column for column in df.select_dtypes(include=["number", "bool"]).columns if not column.startswith("label_")]
    unknown_sector_share = float(df["sector"].eq("Unknown").mean()) if "sector" in df.columns and len(df) else 1.0
    label_coverage = {
        column: round(float(df[column].notna().mean() * 100.0), 2)
        for column in label_cols
    }
    benchmark_window_cols = [
        "benchmark_label_6m_start_date",
        "benchmark_label_6m_end_date",
        "benchmark_label_12m_start_date",
        "benchmark_label_12m_end_date",
    ]
    benchmark_coverage = {
        column: round(float(df[column].notna().mean() * 100.0), 2)
        for column in benchmark_window_cols
        if column in df.columns
    }
    walk_forward_folds = _walk_forward_gate_fold_count(df)
    min_query_size = int(query_sizes.min()) if not query_sizes.empty else 0
    singleton_groups = int((query_sizes == 1).sum()) if not query_sizes.empty else 0
    query_count = int(query_sizes.shape[0])
    fundamental_availability_coverage = (
        float(df["fundamental_available_at"].notna().mean())
        if "fundamental_available_at" in df and len(df)
        else 0.0
    )
    ownership_evidence_coverage = (
        float(
            pd.to_numeric(df["ownership_evidence_available"], errors="coerce")
            .fillna(0.0)
            .gt(0)
            .mean()
        )
        if "ownership_evidence_available" in df and len(df)
        else 0.0
    )
    sources = context.get("sources", {})
    fundamental_configured = bool(sources.get("fundamental_history"))
    ownership_configured = bool(sources.get("ownership_store"))

    gates = {
        "rebalance_dates_30_plus": {
            "passed": query_count >= 30,
            "value": query_count,
            "minimum": 30,
        },
        "no_singleton_query_groups": {
            "passed": singleton_groups == 0,
            "value": singleton_groups,
            "maximum": 0,
        },
        "min_query_group_size_6": {
            "passed": min_query_size >= 6,
            "value": min_query_size,
            "minimum": 6,
        },
        "primary_label_coverage_near_100": {
            "passed": float(df["label_12m_excess"].notna().mean()) >= 0.99 if "label_12m_excess" in df.columns and len(df) else False,
            "value_pct": label_coverage.get("label_12m_excess", 0.0),
            "minimum_pct": 99.0,
        },
        "benchmark_window_coverage_near_100": {
            "passed": all(value >= 99.0 for value in benchmark_coverage.values()) if benchmark_coverage else False,
            "value_pct": benchmark_coverage,
            "minimum_pct": 99.0,
        },
        "unknown_sector_share_below_threshold": {
            "passed": unknown_sector_share <= unknown_sector_threshold,
            "value_pct": round(unknown_sector_share * 100.0, 2),
            "maximum_pct": round(unknown_sector_threshold * 100.0, 2),
        },
        "walk_forward_folds_7_plus": {
            "passed": walk_forward_folds >= 7,
            "value": walk_forward_folds,
            "minimum": 7,
        },
        "pit_membership_hard_filter_applied": {
            "passed": bool(context.get("pit_membership_filter_applied")),
            "eligible_rows_seen": int(context.get("eligible_membership_rows", 0)),
        },
        "configured_pit_fundamentals_have_coverage": {
            "passed": not fundamental_configured or fundamental_availability_coverage > 0.0,
            "applicable": fundamental_configured,
            "value_pct": round(fundamental_availability_coverage * 100.0, 2),
        },
        "configured_pit_ownership_has_evidence": {
            "passed": not ownership_configured or ownership_evidence_coverage > 0.0,
            "applicable": ownership_configured,
            "value_pct": round(ownership_evidence_coverage * 100.0, 2),
        },
    }

    report = {
        "build_timestamp": datetime.now().isoformat(),
        "market": "IN",
        "provider": "bhavcopy_file_backed",
        "date_range": {"start": start, "end": end},
        "dataset": {
            "total_rows": int(len(df)),
            "unique_tickers": int(df["ticker"].nunique()) if "ticker" in df.columns else 0,
            "unique_rebalance_dates": query_count,
            "min_query_size": min_query_size,
            "median_query_size": float(query_sizes.median()) if not query_sizes.empty else 0.0,
            "max_query_size": int(query_sizes.max()) if not query_sizes.empty else 0,
        },
        "sources": sources,
        "skips": context.get("skips", {}),
        "label_coverage": label_coverage,
        "benchmark_window_coverage": benchmark_coverage,
        "feature_coverage": {
            column: round(float(df[column].notna().mean() * 100.0), 2)
            for column in feature_cols
        },
        "phase_feature_availability": {
            "fundamental_available_pct": round(fundamental_availability_coverage * 100.0, 2),
            "ownership_evidence_pct": round(ownership_evidence_coverage * 100.0, 2),
        },
        "sector_distribution": df["sector"].value_counts().to_dict() if "sector" in df.columns else {},
        "gate_results": gates,
        "passed_all_gates": all(item.get("passed") for item in gates.values()),
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, default=str)
    log.info("India bhavcopy build report saved: %s", path)


def build_india_bhavcopy_dataset(
    tickers: list,
    start: str,
    end: str,
    output_path: str,
    price_store_path: str,
    membership_history_path: str,
    benchmark_store_path: str,
    corporate_actions_path: str | None = None,
    benchmark_name: str = "nifty500",
    rebalance_mode: str = "month_end",
    ticker_metadata: Optional[dict[str, dict]] = None,
    unknown_sector_threshold: float = 0.02,
    fundamental_history_path: str | None = None,
    require_pit_fundamentals: bool = False,
    ownership_store_path: str | None = None,
) -> pd.DataFrame:
    """Build the file-backed India bhavcopy LambdaMART dataset."""
    log.info("=" * 70)
    log.info("Building India bhavcopy dataset | %s -> %s | benchmark=%s", start, end, benchmark_name)
    log.info("=" * 70)

    corporate_actions = CorporateActionStore(corporate_actions_path)
    price_store = BhavcopyPriceStore(price_store_path, corporate_actions=corporate_actions)
    membership_store = PITMembershipStore(membership_history_path)
    benchmark_store = BenchmarkStore(benchmark_store_path, benchmark_name=benchmark_name)
    fundamental_store = PITFundamentalStore(fundamental_history_path) if fundamental_history_path else None
    if require_pit_fundamentals and fundamental_store is None:
        raise ValueError("require_pit_fundamentals needs fundamental_history_path")
    ownership_store = OwnershipStore(ownership_store_path) if ownership_store_path else None
    ticker_metadata = ticker_metadata or {}

    available_tickers = set(price_store.available_tickers())
    requested_tickers = set(_dedupe_tickers(tickers)) if tickers else available_tickers
    candidate_tickers = sorted(available_tickers & requested_tickers)
    if not candidate_tickers:
        log.warning("No overlap between requested India universe and bhavcopy price store.")
        return pd.DataFrame()

    rebalance_dates = get_rebalance_dates(start, end, _rebalance_months_for_mode(rebalance_mode))
    if not rebalance_dates:
        log.warning("No rebalance dates generated for India bhavcopy build.")
        return pd.DataFrame()

    checkpoint_dir = _prepare_checkpoint_dir(output_path)
    raw_checkpoint_paths: list[str] = []
    rows_assembled = 0
    skips = {
        "no_pit_membership": 0,
        "no_price_features": 0,
        "no_primary_label": 0,
        "no_pit_fundamentals": 0,
    }
    eligible_membership_rows = 0

    for rdate in rebalance_dates:
        date_str = pd.Timestamp(rdate).strftime("%Y-%m-%d")
        eligible = membership_store.eligible_rows(rdate, candidate_tickers)
        eligible_membership_rows += int(len(eligible))
        if eligible.empty:
            skips["no_pit_membership"] += len(candidate_tickers)
            log.warning("No PIT membership rows for %s.", date_str)
            continue

        rows_for_date = []
        for ticker in eligible["ticker"].dropna().drop_duplicates().tolist():
            membership_meta = membership_store.metadata_for(ticker, rdate)
            price_meta = price_store.metadata_for(ticker)
            static_meta = ticker_metadata.get(ticker, {})
            sector = resolve_market_sector(
                "IN",
                ticker,
                membership_meta.get("sector") or static_meta.get("sector") or "Unknown",
            )

            snapshot = price_store.feature_snapshot(ticker, rdate)
            if not snapshot.features:
                skips["no_price_features"] += 1
                continue

            labels = build_fixed_benchmark_labels(ticker, rdate, price_store, benchmark_store)
            if pd.isna(labels["label_12m_excess"]):
                skips["no_primary_label"] += 1
                continue

            fundamental_record = (
                fundamental_store.latest_record(ticker, rdate)
                if fundamental_store is not None
                else None
            )
            if fundamental_record is None and require_pit_fundamentals:
                skips["no_pit_fundamentals"] += 1
                continue
            fundamental_features = build_pit_fundamental_features(fundamental_record)
            ownership_features = (
                build_ownership_model_features(ownership_store, ticker, rdate)
                if ownership_store is not None
                else {}
            )

            nse_symbol = membership_meta.get("nse_symbol") or price_meta.get("nse_symbol") or static_meta.get("nse_symbol", "")
            isin = membership_meta.get("isin") or price_meta.get("isin") or static_meta.get("isin", "")
            row = {
                "rebalance_date": pd.Timestamp(rdate),
                "ticker": ticker,
                "market": "IN",
                "sector": sector,
                "company_name": membership_meta.get("company_name") or static_meta.get("company_name", ""),
                "exchange": price_meta.get("exchange") or static_meta.get("exchange", "NSE"),
                "country": static_meta.get("country", "India"),
                "currency": static_meta.get("currency", "INR"),
                "isin": isin,
                "nse_symbol": nse_symbol,
                "bse_code": membership_meta.get("bse_code") or static_meta.get("bse_code", ""),
                "index_membership": membership_meta.get("index_membership", ""),
                "industry": membership_meta.get("industry") or static_meta.get("industry", ""),
                "source_sector": membership_meta.get("source_sector") or static_meta.get("source_sector", ""),
                "as_of_date": snapshot.as_of_date,
                "fiscal_period_end": (
                    fundamental_record.get("fundamental_period_end", pd.NaT)
                    if fundamental_record else pd.NaT
                ),
                "price_as_of_date": snapshot.as_of_date,
                "price_feature_as_of_date": snapshot.as_of_date,
                "fundamental_as_of_date": (
                    fundamental_record.get("fundamental_period_end", pd.NaT)
                    if fundamental_record else pd.NaT
                ),
                "fundamental_period_end": (
                    fundamental_record.get("fundamental_period_end", pd.NaT)
                    if fundamental_record else pd.NaT
                ),
                "fundamental_available_at": (
                    fundamental_record.get("fundamental_available_at", pd.NaT)
                    if fundamental_record else pd.NaT
                ),
                "membership_effective_from": membership_meta.get("membership_effective_from", pd.NaT),
                "membership_effective_to": membership_meta.get("membership_effective_to", pd.NaT),
                "membership_available_at": membership_meta.get("membership_available_at", pd.NaT),
                "sector_as_of_date": membership_meta.get("sector_as_of_date", pd.NaT),
                "sector_available_at": membership_meta.get("sector_available_at", pd.NaT),
                "price_adjustment_status": snapshot.adjustment_status,
                "corporate_action_store_path": corporate_actions.path,
                "query_id": pd.Timestamp(rdate).strftime("%Y%m%d"),
                "query_id_mkt": f"{pd.Timestamp(rdate).strftime('%Y%m%d')}_IN",
                "query_id_sector": f"{pd.Timestamp(rdate).strftime('%Y%m%d')}_IN_{sector}",
                "market_cap": (
                    fundamental_record.get("market_cap", np.nan)
                    if fundamental_record else np.nan
                ),
                **snapshot.features,
                **fundamental_features,
                **ownership_features,
                **labels,
            }
            rows_for_date.append(row)

        if rows_for_date:
            checkpoint_df = pd.DataFrame(rows_for_date)
            checkpoint_path = _write_checkpoint(checkpoint_df, checkpoint_dir, rdate)
            raw_checkpoint_paths.append(checkpoint_path)
            rows_assembled += len(checkpoint_df)
            log.info("  %s checkpoint saved: %s (%d rows)", date_str, checkpoint_path, len(checkpoint_df))
            del checkpoint_df
            gc.collect()
        else:
            log.warning("  No bhavcopy rows assembled for %s.", date_str)

    if not raw_checkpoint_paths:
        log.warning("No India bhavcopy rows were produced.")
        return pd.DataFrame()

    df = _stream_enriched_checkpoints_to_parquet(
        raw_checkpoint_paths=raw_checkpoint_paths,
        output_path=output_path,
        start=start,
        end=end,
        include_regime_features=False,
    )
    log.info("India bhavcopy dataset saved: %s (%d rows, %d cols)", output_path, len(df), len(df.columns))

    report_path = output_path.replace(".parquet", "_report.json")
    _save_india_bhavcopy_build_report(
        df,
        start=start,
        end=end,
        path=report_path,
        context={
            "pit_membership_filter_applied": True,
            "eligible_membership_rows": eligible_membership_rows,
            "skips": skips,
            "rows_assembled": rows_assembled,
            "sources": {
                "price_store": price_store_path,
                "membership_history": membership_history_path,
                "benchmark_store": benchmark_store_path,
                "corporate_actions": corporate_actions_path or "",
                "benchmark": benchmark_name,
                "rebalance_mode": rebalance_mode,
                "corporate_action_adjustments_present": corporate_actions.has_adjustments(),
                "fundamental_history": fundamental_history_path or "",
                "require_pit_fundamentals": require_pit_fundamentals,
                "ownership_store": ownership_store_path or "",
            },
        },
        unknown_sector_threshold=unknown_sector_threshold,
    )
    return df


# =============================================================================
# STEP 7 — DATA QUALITY REPORT
# =============================================================================

def _save_build_report(df: pd.DataFrame, market: str,
                        start: str, end: str, path: str) -> None:
    """Generate and save a data quality report for the built dataset."""
    feature_cols = [c for c in df.columns if c.startswith(("market_cap", "alpha_", "price_", "avg_volume_",
                    "avg_delivery_", "roe", "roa",
                    "roic", "operating", "gross", "fcf", "ocf", "revenue", "eps",
                    "debt", "current", "net_debt", "interest", "pe_", "pb_",
                    "ev_", "price_to", "peg", "regime_", "total_asset_", "capex_",
                    "accruals", "shares_outstanding_", "dividend_", "buyback_",
                    "piotroski_", "altman_", "volume_trend_", "ownership_"))]
    label_cols = [c for c in df.columns if c.startswith("label_")]
    sector_relative_cols = [c for c in df.columns if c.endswith(("_sector_percentile", "_sector_zscore"))]
    regime_cols = [c for c in df.columns if c.startswith("regime_")]
    query_sector_sizes = df.groupby("query_id_sector").size() if "query_id_sector" in df.columns else pd.Series(dtype=int)

    report = {
        "build_timestamp": datetime.now().isoformat(),
        "market": market,
        "date_range": {"start": start, "end": end},
        "dataset": {
            "total_rows": len(df),
            "unique_tickers": int(df["ticker"].nunique()),
            "unique_rebalance_dates": int(df["rebalance_date"].nunique()),
            "unique_sectors": int(df["sector"].nunique()),
        },
        "metadata_coverage": {
            col: round((1 - df[col].replace("", np.nan).isna().mean()) * 100, 1)
            for col in [
                "company_name",
                "exchange",
                "country",
                "currency",
                "index_membership",
                "industry",
                "source_sector",
                "isin",
                "nse_symbol",
            ]
            if col in df.columns
        },
        "canonical_sector_distribution": df["sector"].value_counts().to_dict(),
        "query_id_sector_group_stats": {
            "group_count": int(query_sector_sizes.shape[0]),
            "min": int(query_sector_sizes.min()) if not query_sector_sizes.empty else 0,
            "median": float(query_sector_sizes.median()) if not query_sector_sizes.empty else 0.0,
            "max": int(query_sector_sizes.max()) if not query_sector_sizes.empty else 0,
            "singleton_groups": int((query_sector_sizes == 1).sum()) if not query_sector_sizes.empty else 0,
            "under_5_groups": int((query_sector_sizes < 5).sum()) if not query_sector_sizes.empty else 0,
        },
        "label_stats": {
            col: {
                "mean":    round(float(df[col].mean()), 4) if df[col].notna().any() else None,
                "std":     round(float(df[col].std()),  4) if df[col].notna().any() else None,
                "pct_nan": round(df[col].isna().mean() * 100, 1),
            }
            for col in label_cols
        },
        "feature_coverage": {
            col: round((1 - df[col].isna().mean()) * 100, 1)
            for col in feature_cols
        },
        "sector_relative_feature_coverage": {
            col: round((1 - df[col].isna().mean()) * 100, 1)
            for col in sector_relative_cols
        },
        "regime_feature_coverage": {
            col: round((1 - df[col].isna().mean()) * 100, 1)
            for col in regime_cols
        },
        "sector_distribution": df["sector"].value_counts().to_dict(),
        "outperform_rate": round(
            df["label_outperform"].mean() * 100, 1
        ) if "label_outperform" in df.columns else None,
    }

    with open(path, "w") as f:
        json.dump(report, f, indent=2, default=str)
    log.info("Build report saved: %s", path)


# =============================================================================
# STEP 8 — POST-PROCESSING (NORMALIZE, CLEAN, SPLIT)
# =============================================================================

def postprocess_dataset(df: pd.DataFrame,
                         output_dir: str = ".") -> dict:
    """
    Post-process the raw dataset for LambdaMART training.

    Steps:
      1. Remove rows where primary label is NaN
      2. Winsorize features at 1st / 99th percentile (within each rebalance date)
      3. Create train / validation / test split (time-based, NO random shuffle)
      4. Save processed splits

    Returns dict with paths to train/val/test files.
    """
    log.info("Post-processing dataset: %d rows ...", len(df))

    # ── 1. Drop rows with missing primary label ───────────────────────────
    initial = len(df)
    df = df.dropna(subset=["label_12m_excess"])
    log.info("  After dropping NaN labels: %d rows (dropped %d)", len(df), initial - len(df))

    # ── 2. Winsorize features within each rebalance date ──────────────────
    _numeric_cols = set(df.select_dtypes(include=["number", "bool"]).columns)
    feature_cols = [c for c in df.columns if c in _numeric_cols and c.startswith((
                    "market_cap", "alpha_", "price_", "avg_volume_",
                    "avg_delivery_", "roe", "roa",
                    "roic", "operating", "gross", "fcf", "ocf", "revenue", "eps",
                    "debt", "current", "net_debt", "interest", "pe_", "pb_",
                    "ev_", "price_to", "peg", "regime_", "total_asset_", "capex_",
                    "accruals", "shares_outstanding_", "dividend_", "buyback_",
                    "piotroski_", "altman_", "volume_trend_", "ownership_"))]

    def winsorize_group(grp):
        for col in feature_cols:
            if col in grp.columns and grp[col].notna().sum() > 10:
                low = grp[col].quantile(0.01)
                high = grp[col].quantile(0.99)
                grp[col] = grp[col].clip(lower=low, upper=high)
        return grp

    df = df.groupby("rebalance_date", group_keys=False).apply(winsorize_group)
    log.info("  Winsorization complete.")

    # ── 3. Time-based train / validation / test split ─────────────────────
    # CRITICAL: Split is time-based to prevent future leakage.
    # Never use random split for financial time series.
    dates = sorted(df["rebalance_date"].unique())
    n = len(dates)
    train_cutoff = dates[int(n * 0.70)]  # 70% train
    val_cutoff   = dates[int(n * 0.85)]  # 15% val, 15% test

    train = df[df["rebalance_date"] <= train_cutoff].copy()
    val   = df[(df["rebalance_date"] > train_cutoff) &
               (df["rebalance_date"] <= val_cutoff)].copy()
    test  = df[df["rebalance_date"] > val_cutoff].copy()

    log.info("  Train: %d rows (%s - %s)",
             len(train), train["rebalance_date"].min().date(),
             train["rebalance_date"].max().date())
    log.info("  Val:   %d rows (%s - %s)",
             len(val),   val["rebalance_date"].min().date(),
             val["rebalance_date"].max().date())
    log.info("  Test:  %d rows (%s - %s)",
             len(test),  test["rebalance_date"].min().date(),
             test["rebalance_date"].max().date())

    # Save splits
    paths = {}
    for name, split in [("train", train), ("val", val), ("test", test)]:
        p = os.path.join(output_dir, f"lambdamart_{name}.parquet")
        split.to_parquet(p, index=False)
        paths[name] = p
        log.info("  Saved %s: %s", name, p)

    return paths


# =============================================================================
# STEP 9 — XGBOOST LAMBDAMART TRAINER
# =============================================================================

def train_lambdamart(train_path: str, val_path: str,
                     model_save_path: str = "alpha_xgb_lambdamart.json",
                     label_col: str = "label_12m_excess") -> None:
    """
    Train the XGBoost LambdaMART model on the built dataset.

    LambdaMART ranks stocks within each query_id group (rebalance date)
    using the label as the relevance signal. Higher excess return = more
    relevant = should be ranked higher.

    The model output is a ranking score — NOT a probability.
    A higher score = better rank = stronger buy signal.
    """
    try:
        import xgboost as xgb
    except ImportError:
        log.error("XGBoost not installed: pip install xgboost")
        return

    log.info("Loading training data ...")
    train_df = pd.read_parquet(train_path)
    val_df   = pd.read_parquet(val_path)

    feature_cols = [c for c in train_df.columns if c.startswith(("market_cap", "alpha_", "price_",
                    "avg_volume_", "avg_delivery_", "roe",
                    "roa", "roic", "operating", "gross", "fcf", "ocf", "revenue",
                    "eps", "debt", "current", "net_debt", "interest", "pe_", "pb_",
                    "ev_", "price_to", "peg", "regime_", "total_asset_", "capex_",
                    "accruals", "shares_outstanding_", "dividend_", "buyback_",
                    "piotroski_", "altman_", "volume_trend_", "ownership_"))]

    log.info("Features: %d", len(feature_cols))
    log.info("Train rows: %d | Val rows: %d", len(train_df), len(val_df))

    # Build group arrays (required for LambdaMART)
    # group[i] = number of items in query i
    def get_groups(df):
        return df.groupby("query_id", sort=False).size().values

    train_X = train_df[feature_cols].values
    train_y = train_df[label_col].values
    train_groups = get_groups(train_df)

    val_X = val_df[feature_cols].values
    val_y = val_df[label_col].values
    val_groups = get_groups(val_df)

    # Create DMatrix with group info
    dtrain = xgb.DMatrix(train_X, label=train_y, feature_names=feature_cols)
    dtrain.set_group(train_groups)

    dval = xgb.DMatrix(val_X, label=val_y, feature_names=feature_cols)
    dval.set_group(val_groups)

    # LambdaMART parameters
    params = {
        "objective":        "rank:ndcg",   # LambdaMART NDCG objective
        "eval_metric":      "ndcg@5",      # NDCG@5: care about top-5 ranking
        "eta":              0.05,           # Learning rate
        "max_depth":        5,
        "min_child_weight": 5,
        "subsample":        0.8,
        "colsample_bytree": 0.8,
        "reg_alpha":        0.1,            # L1 regularisation
        "reg_lambda":       1.0,            # L2 regularisation
        "tree_method":      "hist",
        "seed":             42,
    }

    log.info("Training LambdaMART model ...")
    model = xgb.train(
        params,
        dtrain,
        num_boost_round=500,
        evals=[(dtrain, "train"), (dval, "val")],
        early_stopping_rounds=30,
        verbose_eval=50,
    )

    model.save_model(model_save_path)
    log.info("Model saved: %s", model_save_path)
    log.info("Best val NDCG@5: %.4f (round %d)",
             model.best_score, model.best_iteration)

    # Feature importance
    importance = model.get_score(importance_type="gain")
    sorted_imp = sorted(importance.items(), key=lambda x: x[1], reverse=True)
    log.info("Top 10 features by gain:")
    for feat, gain in sorted_imp[:10]:
        log.info("  %-35s %.2f", feat, gain)


# =============================================================================
# STEP 10 — INDIA MARKET NOTES
# =============================================================================
"""
INDIA MARKET — IMPORTANT NOTES
================================

For Indian stocks (NSE/BSE), the data pipeline is similar but with these
important differences:

1. POINT-IN-TIME COMPLIANCE
   - BSE/NSE do not have an EDGAR equivalent with reliable XBRL filing dates.
   - Use quarterly reporting deadlines as a conservative proxy:
       Q1 results (Apr-Jun): filed by mid-August  → use Sep 1 as safe date
       Q2 results (Jul-Sep): filed by mid-November → use Dec 1 as safe date
       Q3 results (Oct-Dec): filed by mid-February → use Mar 1 as safe date
       Q4 / Annual (Jan-Mar): filed by end-May    → use Jun 1 as safe date
   - yfinance ticker.financials for NSE stocks returns TTM data.
   - For production, use NSE bulk data API or a paid provider
     (Screener.in Pro, Tijori Finance, or Refinitiv).

2. SECTOR BENCHMARKS
   - Use Nifty sector indices as benchmarks (^CNXIT, ^NSEBANK, etc.)
   - For small/mid-caps not in major sector indices, use Nifty 500 (^NSEI) as fallback.

3. SURVIVORSHIP BIAS
   - NSE delists companies that are suspended for extended periods.
   - For a production dataset, you need a historical list of constituents
     (Nifty 50 historical constituents are available from NSE website as PDF).

4. CURRENCY
   - All Indian metrics are in INR. Do NOT mix USD and INR metrics.
   - Market cap comparison across US and India markets requires FX normalization.

5. ADJUSTMENT
   - Corporate actions (bonus issues, splits, rights) must be adjusted.
   - yfinance auto_adjust=True handles this for most NSE stocks.
"""


# =============================================================================
# CLI ENTRY POINT
# =============================================================================

def _date_years_before(date_str: str, years: int) -> str:
    """Return ISO date exactly years before date_str, with leap-day fallback."""
    end_dt = datetime.strptime(date_str, "%Y-%m-%d").date()
    try:
        start_dt = end_dt.replace(year=end_dt.year - years)
    except ValueError:
        start_dt = end_dt.replace(year=end_dt.year - years, month=2, day=28)
    return start_dt.isoformat()


def _default_end_date() -> str:
    """Runtime default end date for rolling dataset builds."""
    return datetime.now().date().isoformat()


def _load_env_api_key(env_file: str | None = ".env") -> Optional[str]:
    """Load Alpha Vantage key from environment or a simple .env file at runtime."""
    for env_name in ALPHA_VANTAGE_ENV_VARS:
        value = os.getenv(env_name)
        if value:
            return value.strip().strip('"').strip("'")

    if not env_file:
        return None
    env_path = os.path.abspath(env_file)
    if not os.path.exists(env_path):
        return None

    try:
        with open(env_path, "r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                key, value = stripped.split("=", 1)
                if key.strip() in ALPHA_VANTAGE_ENV_VARS:
                    return value.strip().strip('"').strip("'")
    except OSError as exc:
        log.warning("Could not read env file %s: %s", env_path, exc)
    return None


def _dedupe_tickers(tickers: list) -> list:
    """Keep ticker order stable while removing accidental duplicates."""
    return list(dict.fromkeys(tickers))


def _prepare_us_tickers(tickers: list) -> list:
    """Normalize the US universe for known symbol changes and retired names."""
    update = normalize_us_ticker_universe(tickers)
    if update.aliases_applied:
        alias_text = ", ".join(
            f"{old}->{new}" for old, new in sorted(update.aliases_applied.items())
        )
        log.info("Applied ticker aliases: %s", alias_text)
    if update.retired_removed:
        retired_text = ", ".join(
            f"{ticker} ({reason})"
            for ticker, reason in sorted(update.retired_removed.items())
        )
        log.info("Removed retired tickers: %s", retired_text)
    return update.normalized_tickers


def _validate_ticker_universe(market: str, tickers: list, min_tickers: int) -> list:
    """Validate that a selected market has enough unique tickers for ranking."""
    unique_tickers = _dedupe_tickers(tickers)
    if len(unique_tickers) < min_tickers:
        raise ValueError(
            f"{market} universe has {len(unique_tickers)} unique tickers; "
            f"at least {min_tickers} are required. Expand the {market}_TICKERS list "
            "or lower --min-tickers for a smaller experimental run."
        )
    return unique_tickers


def _looks_like_placeholder_path(path: str | None) -> bool:
    if not path:
        return False
    normalized = str(path).strip().replace("\\", "/").lower()
    return (
        normalized.startswith("path/to/")
        or normalized.startswith("/real/path/")
        or normalized.startswith("real/path/")
        or "/path/to/" in normalized
        or normalized in {
            "<path>",
            "<path/to/file>",
            "path",
        }
    )


def _validate_existing_file_arg(parser: argparse.ArgumentParser, arg_name: str, path: str | None, required: bool) -> None:
    """Fail early with a clear message for missing bhavcopy input stores."""
    if not path:
        if required:
            parser.error(f"{arg_name} is required for --price-provider bhavcopy.")
        return
    if _looks_like_placeholder_path(path):
        message = f"{arg_name} still uses the example placeholder '{path}'. Replace it with a real file path"
        if not required:
            message += f" or omit {arg_name} until that optional store exists"
        message += "."
        parser.error(message)
    if not os.path.exists(os.path.abspath(path)):
        message = f"{arg_name} file not found: {os.path.abspath(path)}"
        if not required:
            message += f". Omit {arg_name} if you do not have this optional store yet"
        message += "."
        parser.error(message)


def main():
    parser = argparse.ArgumentParser(
        description="Build LambdaMART training dataset for XGBoost stock ranker"
    )
    parser.add_argument("--market", choices=["US", "IN", "ALL"], default="US",
                        help="Market to build dataset for")
    parser.add_argument("--start", default=None,
                        help="Start date (YYYY-MM-DD). Defaults to --lookback-years before --end.")
    parser.add_argument("--end", default=None,
                        help="End date (YYYY-MM-DD). Defaults to today's date.")
    parser.add_argument("--min-tickers", type=int, default=MIN_TICKER_UNIVERSE_SIZE,
                        help="Minimum unique tickers required for the selected build")
    parser.add_argument("--lookback-years", type=int, default=None,
                        help="Years of history to collect when --start is omitted. Defaults to 20 for IN, 15 otherwise.")
    default_us_output = str(US_DATASETS_ROOT / "lambdamart" / "generated")
    parser.add_argument("--output-dir", default=default_us_output,
                        help="Directory to save output files")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help="Worker threads for network-bound provider fetches and row assembly")
    parser.add_argument("--india-yfinance", action="store_true",
                        help="Convenience mode: build IN dataset with yfinance prices/fundamentals")
    parser.add_argument("--show-yfinance-logs", action="store_true",
                        help="Show yfinance internal HTTP/crumb logs instead of suppressing them")
    parser.add_argument("--data-provider", choices=["yfinance", "alpha_vantage"], default=None,
                        help="Shortcut that sets both price and fundamental providers")
    parser.add_argument("--price-provider", choices=["yfinance", "alpha_vantage", "bhavcopy"], default="yfinance",
                        help="Historical price provider for stock/benchmark labels")
    parser.add_argument("--fundamental-provider", choices=["auto", "yfinance", "alpha_vantage"], default="auto",
                        help="Fundamental statement provider. auto keeps SEC/yfinance behavior for US.")
    parser.add_argument("--alpha-vantage-api-key", default=None,
                        help=f"Alpha Vantage API key. Defaults to ${ALPHA_VANTAGE_ENV_VAR}.")
    parser.add_argument("--env-file", default=str(WORKTREE_ROOT / ".env"),
                        help="Optional .env file to read Alpha Vantage key from at runtime")
    parser.add_argument("--alpha-vantage-cache-dir", default=ALPHA_VANTAGE_DEFAULT_CACHE_DIR,
                        help="Local cache directory for Alpha Vantage responses")
    parser.add_argument("--alpha-vantage-requests-per-minute", type=int,
                        default=ALPHA_VANTAGE_DEFAULT_REQUESTS_PER_MINUTE,
                        help="Shared Alpha Vantage rate limit across workers; set 0 to disable")
    parser.add_argument("--alpha-vantage-symbol-map", default=None,
                        help="Optional JSON/CSV map from project tickers to Alpha Vantage symbols")
    parser.add_argument("--skip-alpha-vantage-symbol-search", action="store_true",
                        help="Disable Alpha Vantage SYMBOL_SEARCH auto-resolution for unmapped India tickers")
    parser.add_argument("--resolve-alpha-vantage-symbols-only", action="store_true",
                        help="Resolve/cache Alpha Vantage symbols for the selected universe, then exit")
    parser.add_argument("--india-universe-csv", default=None,
                        help="Local NSE-style India universe CSV with Symbol and sector/industry metadata")
    parser.add_argument("--india-universe-url", default=NSE_NIFTY500_CONSTITUENTS_URL,
                        help="URL for NSE-style India universe CSV. Defaults to Nifty 500 constituents")
    parser.add_argument("--india-universe-size", type=int, default=DEFAULT_IN_UNIVERSE_SIZE,
                        help="Number of India constituents to target from the universe source")
    parser.add_argument("--bhavcopy-price-store", default=None,
                        help="Normalized India bhavcopy price parquet/csv for --price-provider bhavcopy")
    parser.add_argument("--india-membership-history", default=None,
                        help="PIT index membership parquet/csv for --price-provider bhavcopy")
    parser.add_argument("--corporate-actions", default=None,
                        help="Optional normalized corporate-action adjustment factor parquet/csv; omit if unavailable")
    parser.add_argument("--benchmark-store", default=None,
                        help="Fixed benchmark level parquet/csv for --price-provider bhavcopy")
    parser.add_argument("--benchmark", default="nifty500",
                        help="Benchmark name to select from --benchmark-store, e.g. nifty500")
    parser.add_argument("--rebalance", choices=["month_end", "quarter_end", "semiannual"], default="month_end",
                        help="India bhavcopy rebalance schedule")
    parser.add_argument("--disable-sector-relative-if-unknown-share", type=float, default=0.02,
                        help="Gate threshold for Unknown sector share in the bhavcopy build report")
    parser.add_argument("--reporting-lag-days", type=int, default=75,
                        help="Legacy reporting-lag audit setting; Phase-4 history must provide explicit availability dates")
    parser.add_argument("--india-fundamental-history", default=None,
                        help="Normalized PIT India fundamentals parquet/csv with period and availability dates")
    parser.add_argument("--require-pit-fundamentals", action="store_true",
                        help="Drop India bhavcopy rows without a filed fundamental record available by rebalance")
    parser.add_argument("--ownership-store", default=None,
                        help="Optional Phase-5 ownership SQLite store to join by filing/trade availability date")
    parser.add_argument("--train-model", action="store_true",
                        help="Train LambdaMART model after building dataset")
    parser.add_argument("--skip-eda", action="store_true",
                        help="Skip automatic EDA report generation after dataset split")
    parser.add_argument("--skip-regime-features", action="store_true",
                        help="Skip SPY/VIX/FRED regime feature enrichment")
    parser.add_argument("--label-col", default="label_12m_excess",
                        choices=["label_6m_excess", "label_12m_excess",
                                 "label_blended_6m12m_excess",
                                 "label_6m_excess_sector_demeaned",
                                 "label_12m_excess_sector_demeaned",
                                 "label_blended_6m12m_excess_sector_demeaned",
                                 "label_outperform"],
                        help="Label column to use for training")
    args = parser.parse_args()

    if args.india_yfinance:
        args.market = "IN"
        args.price_provider = "yfinance"
        args.fundamental_provider = "yfinance"
        if args.output_dir == default_us_output:
            args.output_dir = str(INDIA_DATASETS_ROOT / "lambdamart" / "generated_yfinance")
    elif args.price_provider == "bhavcopy":
        args.market = "IN" if args.market == "US" else args.market
        if args.output_dir == default_us_output:
            args.output_dir = str(INDIA_DATASETS_ROOT / "lambdamart" / "v2_bhavcopy")

    if not args.show_yfinance_logs and (
        args.price_provider == "yfinance"
        or args.fundamental_provider in ("auto", "yfinance")
        or args.india_yfinance
    ):
        quiet_yfinance_logs()

    if args.end is None:
        args.end = _default_end_date()
    if args.lookback_years is None:
        args.lookback_years = DEFAULT_IN_LOOKBACK_YEARS if args.market == "IN" else DEFAULT_LOOKBACK_YEARS
    if args.start is None:
        args.start = _date_years_before(args.end, args.lookback_years)

    if args.data_provider:
        args.price_provider = args.data_provider
        args.fundamental_provider = args.data_provider

    if args.price_provider == "bhavcopy":
        if args.market not in ("IN",):
            parser.error("--price-provider bhavcopy currently supports --market IN only.")
        _validate_existing_file_arg(parser, "--bhavcopy-price-store", args.bhavcopy_price_store, required=True)
        _validate_existing_file_arg(parser, "--india-membership-history", args.india_membership_history, required=True)
        _validate_existing_file_arg(parser, "--benchmark-store", args.benchmark_store, required=True)
        _validate_existing_file_arg(parser, "--corporate-actions", args.corporate_actions, required=False)
        _validate_existing_file_arg(parser, "--india-fundamental-history", args.india_fundamental_history, required=False)
        _validate_existing_file_arg(parser, "--ownership-store", args.ownership_store, required=False)
        if args.require_pit_fundamentals and not args.india_fundamental_history:
            parser.error("--require-pit-fundamentals requires --india-fundamental-history")

    # Validate an explicitly supplied database for every market. SQLite creates
    # a new empty file on connect, so failing early prevents a typo from
    # silently turning Phase-5 coverage into zero.
    _validate_existing_file_arg(parser, "--ownership-store", args.ownership_store, required=False)

    os.makedirs(args.output_dir, exist_ok=True)

    alpha_vantage_client = None
    if args.price_provider == "alpha_vantage" or args.fundamental_provider == "alpha_vantage":
        symbol_map = _load_alpha_vantage_symbol_map(args.alpha_vantage_symbol_map)
        api_key = args.alpha_vantage_api_key or _load_env_api_key(args.env_file)
        alpha_vantage_client = AlphaVantageClient(
            api_key=api_key,
            cache_dir=args.alpha_vantage_cache_dir,
            symbol_map=symbol_map,
            max_requests_per_minute=args.alpha_vantage_requests_per_minute,
            auto_resolve_symbols=not args.skip_alpha_vantage_symbol_search,
        )
        log.info("Alpha Vantage enabled with cache directory: %s", args.alpha_vantage_cache_dir)

    datasets = []
    prepared_us_tickers = _prepare_us_tickers(US_TICKERS)
    in_ticker_metadata = {}
    if args.market in ("IN", "ALL"):
        in_universe_tickers, in_ticker_metadata = load_india_universe_metadata(
            universe_csv=args.india_universe_csv,
            universe_url=args.india_universe_url,
            target_size=args.india_universe_size,
            index_name="NIFTY 500",
        )
        log.info(
            "India universe loaded: %d tickers from %s",
            len(in_universe_tickers),
            args.india_universe_csv or args.india_universe_url or "bundled fallback",
        )
    else:
        in_universe_tickers = _dedupe_tickers(IN_TICKERS)

    if args.market == "ALL":
        _validate_ticker_universe(
            "ALL", prepared_us_tickers + in_universe_tickers, args.min_tickers
        )

    if alpha_vantage_client is not None and args.market in ("IN", "ALL") and not args.skip_alpha_vantage_symbol_search:
        resolved_symbols = alpha_vantage_client.warm_symbol_cache(
            in_universe_tickers,
            workers=args.workers,
            ticker_metadata=in_ticker_metadata,
        )
        log.info(
            "Alpha Vantage resolved symbol cache saved to: %s (%d/%d resolved)",
            os.path.join(args.alpha_vantage_cache_dir, ALPHA_VANTAGE_RESOLVED_SYMBOLS_FILE),
            len(resolved_symbols),
            len(in_universe_tickers),
        )
        if args.resolve_alpha_vantage_symbols_only:
            return

    if args.market in ("US", "ALL"):
        us_tickers = (
            _validate_ticker_universe("US", prepared_us_tickers, args.min_tickers)
            if args.market == "US"
            else _dedupe_tickers(prepared_us_tickers)
        )
        df_us = build_dataset(
            market="US",
            tickers=us_tickers,
            start=args.start,
            end=args.end,
            sector_etfs=US_SECTOR_ETFS,
            rebalance_months=US_REBALANCE_MONTHS,
            output_path=os.path.join(args.output_dir, "lambdamart_raw_US.parquet"),
            include_regime_features=not args.skip_regime_features,
            price_provider=args.price_provider,
            fundamental_provider=args.fundamental_provider,
            alpha_vantage_client=alpha_vantage_client,
            workers=args.workers,
            ownership_store_path=args.ownership_store,
        )
        datasets.append(df_us)

    if args.market in ("IN", "ALL"):
        if args.price_provider == "bhavcopy":
            df_in = build_india_bhavcopy_dataset(
                tickers=[],
                start=args.start,
                end=args.end,
                output_path=os.path.join(args.output_dir, "lambdamart_raw_IN.parquet"),
                price_store_path=args.bhavcopy_price_store,
                membership_history_path=args.india_membership_history,
                benchmark_store_path=args.benchmark_store,
                corporate_actions_path=args.corporate_actions,
                benchmark_name=args.benchmark,
                rebalance_mode=args.rebalance,
                ticker_metadata=in_ticker_metadata,
                unknown_sector_threshold=args.disable_sector_relative_if_unknown_share,
                fundamental_history_path=args.india_fundamental_history,
                require_pit_fundamentals=args.require_pit_fundamentals,
                ownership_store_path=args.ownership_store,
            )
        else:
            in_tickers = (
                _validate_ticker_universe("IN", in_universe_tickers, args.min_tickers)
                if args.market == "IN"
                else _dedupe_tickers(in_universe_tickers)
            )
            df_in = build_dataset(
                market="IN",
                tickers=in_tickers,
                start=args.start,
                end=args.end,
                sector_etfs=IN_SECTOR_ETFS,
                rebalance_months=IN_REBALANCE_MONTHS,
                output_path=os.path.join(args.output_dir, "lambdamart_raw_IN.parquet"),
                include_regime_features=not args.skip_regime_features,
                price_provider=args.price_provider,
                fundamental_provider=args.fundamental_provider,
                alpha_vantage_client=alpha_vantage_client,
                workers=args.workers,
                ticker_metadata=in_ticker_metadata,
                ownership_store_path=args.ownership_store,
            )
        datasets.append(df_in)

    if args.market == "ALL" and len(datasets) == 2:
        df_all = pd.concat(datasets, ignore_index=True)
        all_path = os.path.join(args.output_dir, "lambdamart_raw_ALL.parquet")
        df_all.to_parquet(all_path, index=False)
        log.info("Combined dataset saved: %s (%d rows)", all_path, len(df_all))
        final_df = df_all
    else:
        final_df = datasets[0] if datasets else pd.DataFrame()

    if final_df.empty:
        log.error("Dataset is empty. Exiting.")
        return

    # Post-process and split
    split_paths = postprocess_dataset(final_df, output_dir=args.output_dir)

    # Run EDA after dataset creation so each build ships with diagnostics.
    if not args.skip_eda:
        from investment_research.models.fundamental.eda_lambdamart_dataset import run_lambdamart_eda

        eda_dir = os.path.join(args.output_dir, "eda_report")
        eda_paths = run_lambdamart_eda(
            train_path=split_paths["train"],
            val_path=split_paths["val"],
            test_path=split_paths["test"],
            output_dir=eda_dir,
        )
        log.info("EDA report saved:")
        for name, path in eda_paths.items():
            log.info("  %-24s %s", name + ":", path)

    # Optionally train the model
    if args.train_model:
        model_path = os.path.join(args.output_dir, "alpha_xgb_lambdamart.json")
        train_lambdamart(
            train_path=split_paths["train"],
            val_path=split_paths["val"],
            model_save_path=model_path,
            label_col=args.label_col,
        )

    log.info("=" * 70)
    log.info("DONE. Summary of output files:")
    log.info("  Raw dataset:   lambdamart_raw_*.parquet")
    log.info("  Train split:   lambdamart_train.parquet")
    log.info("  Val split:     lambdamart_val.parquet")
    log.info("  Test split:    lambdamart_test.parquet")
    log.info("  Build report:  lambdamart_raw_*_report.json")
    if args.train_model:
        log.info("  Model:         alpha_xgb_lambdamart.json")
    log.info("=" * 70)


if __name__ == "__main__":
    main()
