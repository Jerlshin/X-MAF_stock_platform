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
