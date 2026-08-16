"""India projections: fundamentals, prices, regime inputs, ownership, evidence.

Each adapter reads canonical store rows and returns the market-neutral contract
type the analysis layer consumes, so India-specific normalisation never reaches
an agent.
"""

from investment_research.data.projection.india.india_evidence import (
    IndiaStoredEvidenceFeeder,
)
from investment_research.data.projection.india.india_fundamental import (
    IndiaFundamentalAdapter,
)
from investment_research.data.projection.india.india_ownership import (
    IndiaOwnershipAdapter,
)
from investment_research.data.projection.india.india_price_history import (
    IndiaPriceHistoryAdapter,
    PartialAdjustedPriceHistoryError,
)
from investment_research.data.projection.india.india_regime import IndiaRegimeAdapter

__all__ = [
    "IndiaFundamentalAdapter",
    "IndiaOwnershipAdapter",
    "IndiaPriceHistoryAdapter",
    "IndiaRegimeAdapter",
    "IndiaStoredEvidenceFeeder",
    "PartialAdjustedPriceHistoryError",
]
