"""Repository-to-agent adapters for normalized India data."""

from investment_research.data.adapters.india_evidence import IndiaStoredEvidenceFeeder
from investment_research.data.adapters.india_fundamental import IndiaFundamentalAdapter
from investment_research.data.adapters.india_ownership import IndiaOwnershipAdapter
from investment_research.data.adapters.india_price_history import (
    IndiaPriceHistoryAdapter,
    PartialAdjustedPriceHistoryError,
)
from investment_research.data.adapters.india_regime import IndiaRegimeAdapter

__all__ = [
    "IndiaFundamentalAdapter", "IndiaOwnershipAdapter", "IndiaPriceHistoryAdapter",
    "IndiaRegimeAdapter", "IndiaStoredEvidenceFeeder", "PartialAdjustedPriceHistoryError",
]
