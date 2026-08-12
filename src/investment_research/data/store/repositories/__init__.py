"""Provider-neutral repository implementations."""

from investment_research.data.store.repositories.leases import IngestionLeaseRepository
from investment_research.data.store.repositories.operations import (
    OperationsRepository,
    WatermarkState,
)
from investment_research.data.store.repositories.prices import PriceRepository, UpsertSummary
from investment_research.data.store.repositories.quotes import QuoteRepository
from investment_research.data.store.repositories.company import CompanyRepository
from investment_research.data.store.repositories.evidence import EvidenceRepository
from investment_research.data.store.repositories.lineage import RawPayloadRepository
from investment_research.data.store.repositories.market import MarketRepository
from investment_research.data.store.repositories.screener import ScreenerRepository
from investment_research.data.store.repositories.symbols import SymbolRepository
from investment_research.data.store.records import PriceBarRecord, SymbolRecord

__all__ = [
    "IngestionLeaseRepository",
    "CompanyRepository",
    "EvidenceRepository",
    "MarketRepository",
    "OperationsRepository",
    "PriceBarRecord",
    "PriceRepository",
    "QuoteRepository",
    "RawPayloadRepository",
    "ScreenerRepository",
    "SymbolRecord",
    "SymbolRepository",
    "UpsertSummary",
    "WatermarkState",
]
