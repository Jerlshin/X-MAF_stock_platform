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
#: Every spelling of the India market, including its exchange names. Four
#: modules used to carry their own copy of this set with three different
#: memberships — `capital_returns` and the alias store accepted `"BSE"` while
#: this one rejected it, so the same string meant "India" in one place and
#: "unsupported" in another. Accepting an unambiguous Indian exchange name is
#: not a fail-closed risk: the guarantee `normalize_market` defends is that an
#: *unrecognised* market never quietly resolves to US.
INDIA_MARKET_ALIASES = frozenset({"IN", "INDIA", "INDIAN", "NSE", "BSE"})

#: Exchange suffixes that identify an India-listed symbol.
INDIA_TICKER_SUFFIXES = (".NS", ".BO")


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


def market_for_ticker(ticker: str, market: str | None = None) -> str:
    """Classify which market a *symbol* belongs to.

    This is the lenient counterpart to :func:`normalize_market`, and the two
    answer different questions. `normalize_market` resolves the market a *run*
    was asked for and raises on an unrecognised one, because scoring an unknown
    market against US contracts is a silent wrong answer. This function
    classifies a symbol that already exists, falls back to the exchange suffix
    when no usable hint is given, and never raises.

    Three modules implemented the suffix rule separately — the alias store, the
    evidence aggregator, and the capital-returns engine — which is how the alias
    sets drifted apart in the first place.
    """

    explicit = str(market or "").strip().upper().replace("-", "_")
    if explicit in US_MARKET_ALIASES:
        return "US"
    if explicit in INDIA_MARKET_ALIASES:
        return "INDIA"
    return "INDIA" if str(ticker).upper().endswith(INDIA_TICKER_SUFFIXES) else "US"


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
    "INDIA_TICKER_SUFFIXES",
    "MARKET_BENCHMARKS",
    "US_MARKET_ALIASES",
    "market_for_ticker",
    "normalize_market",
    "normalize_ticker_for_market",
    "parse_tickers",
]
