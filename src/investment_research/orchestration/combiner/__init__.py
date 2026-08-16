"""Signal-combination layer for final stock recommendations."""

from investment_research.orchestration.combiner.engine import CombinerEngine
from investment_research.contracts.scoring import CombinedRecommendation

__all__ = ["CombinerEngine", "CombinedRecommendation"]
