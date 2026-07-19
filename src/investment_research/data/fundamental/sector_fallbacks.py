"""Static sector fallbacks for dataset builders.

These mappings are only used when live metadata does not provide a usable
sector. Keep values aligned with the sector names used by datasetBuilder's
benchmark ETF maps.
"""

from __future__ import annotations

from typing import Optional


UNKNOWN_SECTOR = "Unknown"

US_SECTOR_ALIASES: dict[str, str] = {
    "Financial Services": "Financials",
    "Healthcare": "Health Care",
    "Consumer Cyclical": "Consumer Discretionary",
    "Consumer Defensive": "Consumer Staples",
    "Basic Materials": "Materials",
}


def _sector_entries(sector: str, tickers: tuple[str, ...]) -> dict[str, str]:
    return {ticker: sector for ticker in tickers}


US_TICKER_SECTOR_FALLBACK: dict[str, str] = {
    **_sector_entries(
        "Technology",
        (
            "AAPL", "MSFT", "NVDA", "ADBE", "INTC", "CSCO", "CRM", "ACN",
            "AVGO", "TXN", "QCOM", "IBM", "ORCL", "INTU", "AMD", "ADI",
            "LRCX", "KLAC", "MU", "CDNS", "SNPS", "APH", "MSI", "ADSK",
            "FTNT", "FICO", "ROP", "CTSH", "GLW", "IT", "HPQ", "MPWR",
            "ON", "ANSS", "NTAP", "TER", "WDC", "PTC", "LDOS", "STX",
            "TDY", "SWKS",
        ),
    ),
    **_sector_entries(
        "Communication Services",
        (
            "GOOGL", "GOOG", "META", "DIS", "NFLX", "CMCSA", "T", "VZ",
            "EA", "CHTR", "OMC",
        ),
    ),
    **_sector_entries(
        "Consumer Discretionary",
        (
            "AMZN", "TSLA", "HD", "MCD", "BKNG", "LOW", "TJX", "SBUX",
            "NKE", "CMG", "ORLY", "MAR", "RCL", "AZO", "ROST", "DHI",
            "LEN", "YUM", "F", "LULU", "EBAY", "TSCO", "PHM", "EXPE",
            "DRI", "BBY", "NVR", "GRMN",
        ),
    ),
    **_sector_entries(
        "Consumer Staples",
        (
            "PG", "PEP", "KO", "WMT", "PM", "COST", "MDLZ", "MO", "CL",
            "KMB", "KR", "GIS", "MNST", "CHD", "CLX", "MKC", "DG", "K",
        ),
    ),
    **_sector_entries(
        "Health Care",
        (
            "JNJ", "UNH", "ABT", "PFE", "MRK", "LLY", "DHR", "BMY",
            "ABBV", "AMGN", "TMO", "ISRG", "SYK", "GILD", "BSX", "VRTX",
            "ELV", "CI", "MCK", "REGN", "ZTS", "HCA", "COR", "HUM", "IDXX",
            "IQV", "A", "MTD", "CAH", "STE", "WST", "PODD", "ZBH",
            "LH", "HOLX", "COO", "MOH", "BAX", "DGX",
        ),
    ),
    **_sector_entries(
        "Financials",
        (
            "BRK-B", "JPM", "V", "MA", "GS", "MS", "BAC", "WFC", "C",
            "SPGI", "PGR", "BLK", "SCHW", "CB", "MMC", "MRSH", "BX",
            "CME", "ICE", "FI", "FISV", "MCO", "AON", "USB", "PNC",
            "AJG", "APO", "COF", "BK", "TRV", "TFC", "AFL", "ALL",
            "MET", "AMP", "AIG", "PRU", "ACGL", "MSCI", "FIS", "WTW",
            "BRO", "GPN", "TROW", "FITB", "STT", "MTB", "HBAN", "NTRS",
            "CBOE", "RF", "CINF", "HIG",
        ),
    ),
    **_sector_entries(
        "Industrials",
        (
            "HON", "CAT", "GE", "MMM", "RTX", "BA", "UPS", "FDX", "AXON",
            "UNP", "ETN", "DE", "ADP", "WM", "TT", "PH", "TDG",
            "ITW", "EMR", "NOC", "GD", "CTAS", "CSX", "JCI", "NSC",
            "PAYX", "PCAR", "GWW", "URI", "CMI", "LHX", "TEL", "FAST",
            "AME", "VRSK", "ODFL", "IR", "RSG", "EFX", "WAB", "DAL",
            "ROK", "CSGP", "DOV", "BR", "TYL", "ROL", "EXPD", "J",
            "TXT", "IEX", "MAS", "UAL", "LUV", "GEV", "XYL",
        ),
    ),
    **_sector_entries(
        "Energy",
        (
            "XOM", "CVX", "COP", "EOG", "WMB", "OKE", "KMI", "MPC", "PSX",
            "VLO", "HES", "TRGP",
        ),
    ),
    **_sector_entries(
        "Materials",
        (
            "SHW", "ECL", "APD", "LIN", "FCX", "NEM", "MLM", "VMC", "NUE",
            "DD", "PPG", "LYB", "IFF", "PKG", "BALL",
        ),
    ),
    **_sector_entries(
        "Real Estate",
        (
            "AMT", "EQIX", "WELL", "DLR", "PSA", "O", "SPG", "CCI", "EXR",
            "CBRE", "AVB", "IRM", "EQR", "SBAC", "INVH", "WY", "ARE",
            "ESS", "MAA",
        ),
    ),
    **_sector_entries(
        "Utilities",
        (
            "NEE", "SO", "DUK", "AEP", "D", "EXC", "PEG", "SRE", "XEL",
            "PCG", "ED", "EIX", "AWK", "DTE", "PPL", "WEC", "ES", "AEE",
            "FE", "ATO", "CMS", "NRG",
        ),
    ),
}


def get_us_sector_fallback(ticker: str, default: str = UNKNOWN_SECTOR) -> str:
    """Return a static US sector fallback for a ticker."""
    return canonicalize_us_sector(US_TICKER_SECTOR_FALLBACK.get(str(ticker).upper(), default))


def canonicalize_us_sector(sector: Optional[str]) -> str:
    """Normalize yfinance sector names to the benchmark ETF sector keys."""
    if sector is None:
        return UNKNOWN_SECTOR
    normalized = str(sector).strip()
    if not normalized:
        return UNKNOWN_SECTOR
    return US_SECTOR_ALIASES.get(normalized, normalized)


def resolve_us_sector(ticker: str, metadata_sector: Optional[str]) -> str:
    """Prefer live metadata sector, then static fallback, then Unknown."""
    if metadata_sector and str(metadata_sector).strip():
        return canonicalize_us_sector(metadata_sector)
    return get_us_sector_fallback(ticker)
