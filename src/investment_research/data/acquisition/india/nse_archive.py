"""Addressing for the public NSE archive: URLs, filenames, and request headers.

Where a file lives on NSE's servers and what headers NSE requires to serve it
are *transport* facts, so they belong to acquisition. They were defined inside
`data/ingestion/bhavcopy/download.py`, which made
`data/acquisition/india/nse_indices.py` — a plain HTTP provider — import the
ingestion layer to learn a URL, and left a second copy of ``NSE_HEADERS`` in
`research/diagnostics/`. Two copies of a User-Agent that NSE can reject is a
failure mode with no symptom other than an empty file.

This module performs no I/O. It only says where to ask and how to ask.

The filename helpers are here with the URLs deliberately: the archive's naming
convention and its URL layout change together, and the UDIFF cutover
(2024-07-08) is expressed once, in both.
"""

from __future__ import annotations

from datetime import date

NSE_HOME_URL = "https://www.nseindia.com/"

BHAVCOPY_URL_TEMPLATES = (
    "https://archives.nseindia.com/content/historical/EQUITIES/{year}/{mon}/cm{day}{mon}{year}bhav.csv.zip",
    "https://www.nseindia.com/content/historical/EQUITIES/{year}/{mon}/cm{day}{mon}{year}bhav.csv.zip",
    "https://www1.nseindia.com/content/historical/EQUITIES/{year}/{mon}/cm{day}{mon}{year}bhav.csv.zip",
)

#: NSE replaced the legacy bhavcopy with the UDiFF format on this session.
UDIFF_BHAVCOPY_START = date(2024, 7, 8)
UDIFF_BHAVCOPY_URL_TEMPLATE = (
    "https://nsearchives.nseindia.com/content/cm/"
    "BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip"
)

SEC_BHAVDATA_URL_TEMPLATES = (
    "https://archives.nseindia.com/products/content/sec_bhavdata_full_{day}{month}{year}.csv",
    "https://www.nseindia.com/products/content/sec_bhavdata_full_{day}{month}{year}.csv",
)

INDEX_CLOSE_URL_TEMPLATES = (
    "https://archives.nseindia.com/content/indices/ind_close_all_{day}{month}{year}.csv",
    "https://www.nseindia.com/content/indices/ind_close_all_{day}{month}{year}.csv",
)

NIFTY500_CONSTITUENT_URLS = (
    "https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
    "https://www.nseindia.com/content/indices/ind_nifty500list.csv",
)

#: NSE rejects requests without browser-like headers. One definition only.
NSE_HEADERS = {
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
    "Referer": "https://www.nseindia.com/",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "X-Requested-With": "XMLHttpRequest",
}


def _date_tokens(target: date) -> dict[str, str | int]:
    return {
        "year": target.year,
        "mon": target.strftime("%b").upper(),
        "day": target.strftime("%d"),
        "month": target.strftime("%m"),
    }


def bhavcopy_filename(target: date) -> str:
    if target >= UDIFF_BHAVCOPY_START:
        return f"BhavCopy_NSE_CM_0_0_0_{target.strftime('%Y%m%d')}_F_0000.csv.zip"
    return f"cm{target.strftime('%d')}{target.strftime('%b').upper()}{target.year}bhav.csv.zip"


def sec_bhavdata_filename(target: date) -> str:
    return f"sec_bhavdata_full_{target.strftime('%d%m%Y')}.csv"


def index_close_filename(target: date) -> str:
    return f"ind_close_all_{target.strftime('%d%m%Y')}.csv"


def bhavcopy_urls(target: date) -> tuple[str, ...]:
    if target >= UDIFF_BHAVCOPY_START:
        return (UDIFF_BHAVCOPY_URL_TEMPLATE.format(yyyymmdd=target.strftime("%Y%m%d")),)
    tokens = _date_tokens(target)
    return tuple(template.format(**tokens) for template in BHAVCOPY_URL_TEMPLATES)


def sec_bhavdata_urls(target: date) -> tuple[str, ...]:
    tokens = _date_tokens(target)
    return tuple(template.format(**tokens) for template in SEC_BHAVDATA_URL_TEMPLATES)


def index_close_urls(target: date) -> tuple[str, ...]:
    tokens = _date_tokens(target)
    return tuple(template.format(**tokens) for template in INDEX_CLOSE_URL_TEMPLATES)


__all__ = [
    "BHAVCOPY_URL_TEMPLATES",
    "INDEX_CLOSE_URL_TEMPLATES",
    "NIFTY500_CONSTITUENT_URLS",
    "NSE_HEADERS",
    "NSE_HOME_URL",
    "SEC_BHAVDATA_URL_TEMPLATES",
    "UDIFF_BHAVCOPY_START",
    "UDIFF_BHAVCOPY_URL_TEMPLATE",
    "bhavcopy_filename",
    "bhavcopy_urls",
    "index_close_filename",
    "index_close_urls",
    "sec_bhavdata_filename",
    "sec_bhavdata_urls",
]
