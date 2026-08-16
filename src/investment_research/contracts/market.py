"""Market vocabulary shared across every layer.

The benchmark index for a market is referenced by regime classification, by the
report's price facts, and by the training panels. It is a fact about a market,
not a deployment setting.
"""

from __future__ import annotations

#: Index used as the market benchmark for relative performance and regime.
MARKET_BENCHMARKS = {
    "US": "^GSPC",
    "INDIA": "^NSEI",
}

__all__ = ["MARKET_BENCHMARKS"]
