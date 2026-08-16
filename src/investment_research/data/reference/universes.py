"""Default ticker universes for each supported market.

These are the universes used when a caller does not name tickers explicitly,
plus the index memberships used to pick a benchmark. Market-specific by
definition: reference data is one of the three layers where the market axis is
allowed to appear.
"""

from __future__ import annotations

DEFAULT_US_TICKERS = (
    "AAPL",
    "MSFT",
    "GOOGL",
    "GOOG",
    "AMZN",
    "META",
    "NVDA",
    "TSLA",
    "AVGO",
    "JPM",
    "V",
    "MA",
    "UNH",
    "LLY",
)

DEFAULT_INDIA_TICKERS = (
    "RELIANCE.NS",
    "TCS.NS",
    "HDFCBANK.NS",
    "INFY.NS",
    "ICICIBANK.NS",
    "SBIN.NS",
    "BHARTIARTL.NS",
    "LT.NS",
    "AXISBANK.NS",
    "ITC.NS",
)

# These named reference groups make the UI's index filter useful without a
# network request. They are intentionally intersected with the project's model
# universe, so the sidebar never offers a stock that the pipeline cannot score.
US_DOW_30_TICKERS = frozenset(
    {
        "AAPL", "AMGN", "AMZN", "AXP", "BA", "CAT", "CRM", "CSCO", "CVX", "DIS",
        "GS", "HD", "HON", "IBM", "JNJ", "JPM", "KO", "MCD", "MMM", "MRK", "MSFT",
        "NKE", "NVDA", "PG", "SHW", "TRV", "UNH", "V", "VZ", "WMT",
    }
)
US_NASDAQ_100_TICKERS = frozenset(
    {
        "AAPL", "ADBE", "ADI", "ADP", "ADSK", "AEP", "AMD", "AMGN", "AMZN", "AVGO",
        "AXON", "BKNG", "CDNS", "CHTR", "CMCSA", "COST", "CSCO", "CSGP", "CSX",
        "CTAS", "CTSH", "EA", "EXC", "FAST", "FTNT", "GILD", "GOOG", "GOOGL", "HON",
        "IDXX", "INTC", "INTU", "ISRG", "KLAC", "LIN", "LRCX", "LULU", "MAR", "MDLZ",
        "META", "MNST", "MSFT", "MU", "NFLX", "NVDA", "ODFL", "ON", "ORLY", "PAYX",
        "PCAR", "PEP", "QCOM", "REGN", "ROP", "ROST", "SBUX", "SNPS", "TSLA", "VRSK",
        "VRTX", "XEL",
    }
)
INDIA_NIFTY_50_TICKERS = frozenset(
    {
        "ADANIENT.NS", "ADANIPORTS.NS", "APOLLOHOSP.NS", "ASIANPAINT.NS",
        "AXISBANK.NS", "BAJAJ-AUTO.NS", "BAJFINANCE.NS", "BAJAJFINSV.NS", "BEL.NS",
        "BHARTIARTL.NS", "BPCL.NS", "BRITANNIA.NS", "CIPLA.NS", "COALINDIA.NS",
        "DRREDDY.NS", "EICHERMOT.NS", "ETERNAL.NS", "GRASIM.NS", "HCLTECH.NS",
        "HDFCBANK.NS", "HDFCLIFE.NS", "HEROMOTOCO.NS", "HINDALCO.NS", "HINDUNILVR.NS",
        "ICICIBANK.NS", "INDUSINDBK.NS", "INFY.NS", "ITC.NS", "JIOFIN.NS",
        "JSWSTEEL.NS", "KOTAKBANK.NS", "LT.NS", "M&M.NS", "MARUTI.NS",
        "NESTLEIND.NS", "NTPC.NS", "ONGC.NS", "POWERGRID.NS", "RELIANCE.NS",
        "SBILIFE.NS", "SBIN.NS", "SHRIRAMFIN.NS", "SUNPHARMA.NS", "TATACONSUM.NS",
        "TATAMOTORS.NS", "TATASTEEL.NS", "TCS.NS", "TECHM.NS", "TITAN.NS",
        "TRENT.NS", "ULTRACEMCO.NS", "WIPRO.NS",
    }
)

INDIA_NIFTY_BANK_TICKERS = frozenset(
    {
        "AUBANK.NS", "AXISBANK.NS", "BANDHANBNK.NS", "BANKBARODA.NS", "FEDERALBNK.NS",
        "HDFCBANK.NS", "ICICIBANK.NS", "IDFCFIRSTB.NS", "INDUSINDBK.NS",
        "KOTAKBANK.NS", "PNB.NS", "SBIN.NS",
    }
)
INDIA_NIFTY_IT_TICKERS = frozenset(
    {
        "COFORGE.NS", "HCLTECH.NS", "INFY.NS", "LTIM.NS", "LTTS.NS", "MPHASIS.NS",
        "PERSISTENT.NS", "TCS.NS", "TECHM.NS", "WIPRO.NS",
    }
)

US_DOW_30_TICKERS = frozenset(
    {
        "AAPL", "AMGN", "AMZN", "AXP", "BA", "CAT", "CRM", "CSCO", "CVX", "DIS",
        "GS", "HD", "HON", "IBM", "JNJ", "JPM", "KO", "MCD", "MMM", "MRK", "MSFT",
        "NKE", "NVDA", "PG", "SHW", "TRV", "UNH", "V", "VZ", "WMT",
    }
)

US_NASDAQ_100_TICKERS = frozenset(
    {
        "AAPL", "ADBE", "ADI", "ADP", "ADSK", "AEP", "AMD", "AMGN", "AMZN", "AVGO",
        "AXON", "BKNG", "CDNS", "CHTR", "CMCSA", "COST", "CSCO", "CSGP", "CSX",
        "CTAS", "CTSH", "EA", "EXC", "FAST", "FTNT", "GILD", "GOOG", "GOOGL", "HON",
        "IDXX", "INTC", "INTU", "ISRG", "KLAC", "LIN", "LRCX", "LULU", "MAR", "MDLZ",
        "META", "MNST", "MSFT", "MU", "NFLX", "NVDA", "ODFL", "ON", "ORLY", "PAYX",
        "PCAR", "PEP", "QCOM", "REGN", "ROP", "ROST", "SBUX", "SNPS", "TSLA", "VRSK",
        "VRTX", "XEL",
    }
)

INDIA_NIFTY_50_TICKERS = frozenset(
    {
        "ADANIENT.NS", "ADANIPORTS.NS", "APOLLOHOSP.NS", "ASIANPAINT.NS",
        "AXISBANK.NS", "BAJAJ-AUTO.NS", "BAJFINANCE.NS", "BAJAJFINSV.NS", "BEL.NS",
        "BHARTIARTL.NS", "BPCL.NS", "BRITANNIA.NS", "CIPLA.NS", "COALINDIA.NS",
        "DRREDDY.NS", "EICHERMOT.NS", "ETERNAL.NS", "GRASIM.NS", "HCLTECH.NS",
        "HDFCBANK.NS", "HDFCLIFE.NS", "HEROMOTOCO.NS", "HINDALCO.NS", "HINDUNILVR.NS",
        "ICICIBANK.NS", "INDUSINDBK.NS", "INFY.NS", "ITC.NS", "JIOFIN.NS",
        "JSWSTEEL.NS", "KOTAKBANK.NS", "LT.NS", "M&M.NS", "MARUTI.NS",
        "NESTLEIND.NS", "NTPC.NS", "ONGC.NS", "POWERGRID.NS", "RELIANCE.NS",
        "SBILIFE.NS", "SBIN.NS", "SHRIRAMFIN.NS", "SUNPHARMA.NS", "TATACONSUM.NS",
        "TATAMOTORS.NS", "TATASTEEL.NS", "TCS.NS", "TECHM.NS", "TITAN.NS",
        "TRENT.NS", "ULTRACEMCO.NS", "WIPRO.NS",
    }
)

#: Default universe when no market is specified.
DEFAULT_TICKERS = ("GOOGL", "MSFT", "AAPL")

__all__ = [
    "DEFAULT_INDIA_TICKERS",
    "DEFAULT_TICKERS",
    "DEFAULT_US_TICKERS",
    "INDIA_NIFTY_50_TICKERS",
    "INDIA_NIFTY_BANK_TICKERS",
    "INDIA_NIFTY_IT_TICKERS",
    "US_DOW_30_TICKERS",
    "US_NASDAQ_100_TICKERS",
]


# The full project universes used by dataset builds and the ticker catalog.
# They were declared inside the dataset builder, so listing the tickers a
# caller may choose from required importing the training stack.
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

