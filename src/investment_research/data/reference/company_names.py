"""Display-name overrides for tickers whose provider name is poor or absent.

Consumed by the report surfaces and by the news alias builder, which needs a
company's human name to match articles to a symbol. That consumer previously
imported this table *upward* from the pipeline composition root.
"""

from __future__ import annotations

COMPANY_NAME_OVERRIDES = {
    "AAPL": "Apple Inc.",
    "MSFT": "Microsoft Corp.",
    "GOOGL": "Alphabet Inc. Class A",
    "GOOG": "Alphabet Inc. Class C",
    "AMZN": "Amazon.com Inc.",
    "META": "Meta Platforms Inc.",
    "NVDA": "NVIDIA Corp.",
    "TSLA": "Tesla Inc.",
    "BRK-B": "Berkshire Hathaway Inc.",
    "JPM": "JPMorgan Chase & Co.",
    "JNJ": "Johnson & Johnson",
    "V": "Visa Inc.",
    "PG": "Procter & Gamble Co.",
    "HD": "Home Depot Inc.",
    "MA": "Mastercard Inc.",
    "UNH": "UnitedHealth Group Inc.",
    "DIS": "Walt Disney Co.",
    "ADBE": "Adobe Inc.",
    "NFLX": "Netflix Inc.",
    "CMCSA": "Comcast Corp.",
    "PEP": "PepsiCo Inc.",
    "KO": "Coca-Cola Co.",
    "INTC": "Intel Corp.",
    "CSCO": "Cisco Systems Inc.",
    "VZ": "Verizon Communications Inc.",
    "ABT": "Abbott Laboratories",
    "PFE": "Pfizer Inc.",
    "MRK": "Merck & Co.",
    "T": "AT&T Inc.",
    "XOM": "Exxon Mobil Corp.",
    "CVX": "Chevron Corp.",
    "WMT": "Walmart Inc.",
    "CRM": "Salesforce Inc.",
    "ACN": "Accenture plc",
    "AVGO": "Broadcom Inc.",
    "TXN": "Texas Instruments Inc.",
    "QCOM": "Qualcomm Inc.",
    "HON": "Honeywell International Inc.",
    "PM": "Philip Morris International Inc.",
    "LLY": "Eli Lilly and Co.",
    "COST": "Costco Wholesale Corp.",
    "MCD": "McDonald's Corp.",
    "NEE": "NextEra Energy Inc.",
    "DHR": "Danaher Corp.",
    "BMY": "Bristol Myers Squibb Co.",
    "AMGN": "Amgen Inc.",
    "IBM": "International Business Machines Corp.",
    "ORCL": "Oracle Corp.",
    "CAT": "Caterpillar Inc.",
    "GS": "Goldman Sachs Group Inc.",
    "MS": "Morgan Stanley",
    "BAC": "Bank of America Corp.",
    "WFC": "Wells Fargo & Co.",
    "C": "Citigroup Inc.",
}

__all__ = ["COMPANY_NAME_OVERRIDES"]
