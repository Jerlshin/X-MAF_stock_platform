"""Market vocabulary shared across every layer.

The benchmark index for a market is referenced by regime classification, by the
report's price facts, and by the training panels. It is a fact about a market,
not a deployment setting.

Alias normalisation lives here for the same reason. It was defined inside the
LambdaMART feature-contract module, so *any* caller that merely wanted to turn
`"IN"` into `"INDIA"` — the HTTP layer, the ticker catalog, the pipeline —
had to import the model-scoring stack to do it. The rule it encodes is
vocabulary, not scoring policy: `MARKET_CONTRACT_CONFIGS` and
`MARKET_MODEL_CONFIGS` are keyed by its output, and stay where they are.
"""

from __future__ import annotations

from typing import Iterable

#: Index used as the market benchmark for relative performance and regime.
MARKET_BENCHMARKS = {
    "US": "^GSPC",
    "INDIA": "^NSEI",
}

US_MARKET_ALIASES = frozenset({"US", "USA", "UNITED_STATES", "UNITED STATES"})
INDIA_MARKET_ALIASES = frozenset({"IN", "INDIA", "INDIAN", "NSE"})


def normalize_market(market: str | None) -> str:
    """Normalise a market alias to a canonical market key.

    Raises for an unrecognised market rather than defaulting to US: silently
    scoring an unknown market against US contracts is exactly the kind of
    quiet wrong answer the fail-closed rule exists to prevent.
    """

    raw = (market or "US").strip().upper().replace("-", "_")
    if raw in US_MARKET_ALIASES:
        return "US"
    if raw in INDIA_MARKET_ALIASES:
        return "INDIA"
    raise ValueError(f"Unsupported LambdaMART market: {market!r}")


def normalize_ticker_for_market(ticker: str, market: str) -> str:
    """Apply a market's symbol convention to one ticker.

    India quotes carry an exchange suffix (`TCS` -> `TCS.NS`); US symbols do
    not. Returns an empty string for blank input so callers can filter.
    """

    cleaned = ticker.strip().upper()
    if not cleaned:
        return ""
    if market == "INDIA" and "." not in cleaned:
        return f"{cleaned}.NS"
    return cleaned


def parse_tickers(values: Iterable[str] | str, *, market: str | None = "US") -> list[str]:
    """Normalize ticker input from CLI strings, comma groups, or JSON lists."""

    if isinstance(values, str):
        raw_values: Iterable[str] = [values]
    else:
        raw_values = values

    normalized_market = normalize_market(market)
    tickers: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        for part in str(raw).split(","):
            ticker = normalize_ticker_for_market(part, normalized_market)
            if ticker and ticker not in seen:
                tickers.append(ticker)
                seen.add(ticker)
    return tickers


__all__ = [
    "INDIA_MARKET_ALIASES",
    "MARKET_BENCHMARKS",
    "US_MARKET_ALIASES",
    "normalize_market",
    "normalize_ticker_for_market",
    "parse_tickers",
]
