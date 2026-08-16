"""Backward-compatible surface for the evidence connectors.

SHIM: the feeders and the aggregator moved to
`data/acquisition/feeds/`, and the signal schemas moved to
`contracts/evidence.py`. This module keeps the old spelling working; remove it
once no caller imports from `xmaf.connectors`.
"""

from investment_research.contracts.evidence import (
    ContentType,
    IngestedSignal,
    IngestionRequest,
)
from investment_research.data.acquisition.feeds.aggregator import UnifiedDataFeeder
from investment_research.data.acquisition.feeds.feeders import (
    AlpacaNewsFeeder,
    BaseFeeder,
    FMPTranscriptFeeder,
    RedditSocialFeeder,
    YFinanceNewsFeeder,
    parse_timestamp,
)

__all__ = [
    "AlpacaNewsFeeder",
    "BaseFeeder",
    "ContentType",
    "FMPTranscriptFeeder",
    "IngestedSignal",
    "IngestionRequest",
    "RedditSocialFeeder",
    "UnifiedDataFeeder",
    "YFinanceNewsFeeder",
    "parse_timestamp",
]
