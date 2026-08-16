"""Ticker maintenance helpers for dataset builders.

Keeps small bits of market-structure churn out of the main builder:
symbol changes, acquired/delisted names, and a normalized US universe.
"""

from __future__ import annotations

from dataclasses import dataclass


US_TICKER_ALIASES: dict[str, str] = {
    # Fiserv returned to its long-running Nasdaq symbol on 2025-11-11.
    "FI": "FISV",
    # Marsh McLennan rebranded its ticker to MRSH on 2026-01-14.
    "MMC": "MRSH",
}


US_RETIRED_TICKERS: dict[str, str] = {
    # Synopsys completed its acquisition on 2025-07-17.
    "ANSS": "Acquired by Synopsys",
    # Chevron completed its acquisition on 2025-07-18.
    "HES": "Acquired by Chevron",
    # Mars closed the Kellanova acquisition on 2025-12-11.
    "K": "Delisted after Mars acquisition",
}


@dataclass(frozen=True)
class TickerUniverseUpdate:
    normalized_tickers: list[str]
    aliases_applied: dict[str, str]
    retired_removed: dict[str, str]


def normalize_us_ticker_universe(tickers: list[str]) -> TickerUniverseUpdate:
    """Apply known alias and retirement rules to a US ticker universe."""
    aliases_applied: dict[str, str] = {}
    retired_removed: dict[str, str] = {}
    normalized: list[str] = []
    seen: set[str] = set()

    for raw_ticker in tickers:
        ticker = str(raw_ticker).upper()
        if ticker in US_RETIRED_TICKERS:
            retired_removed[ticker] = US_RETIRED_TICKERS[ticker]
            continue

        replacement = US_TICKER_ALIASES.get(ticker, ticker)
        if replacement != ticker:
            aliases_applied[ticker] = replacement

        if replacement not in seen:
            normalized.append(replacement)
            seen.add(replacement)

    return TickerUniverseUpdate(
        normalized_tickers=normalized,
        aliases_applied=aliases_applied,
        retired_removed=retired_removed,
    )
