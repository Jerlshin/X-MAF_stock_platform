"""Sector ETF proxies and the macro series the regime features are built from.

Reference data by definition: which ETF stands in for a sector, and which FRED
series is the ten-year yield, are facts about a market rather than anything the
pipeline computes. They were declared inside the dataset builder, which is why
reaching them meant importing it.
"""

from __future__ import annotations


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


REGIME_FRED_SERIES = {
    "DGS10": "dgs10",
    "DGS2": "dgs2",
    "FEDFUNDS": "fed_funds",
}

