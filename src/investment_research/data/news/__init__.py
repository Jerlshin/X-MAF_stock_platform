"""Persistent, point-in-time news ingestion support."""

from investment_research.data.news.aliases import (
    CompanyAlias,
    CompanyAliasStore,
    EntityMatch,
)
from investment_research.data.evidence.planner import NewsQueryPlanner, QuerySpec
from investment_research.data.evidence.store import NewsArticle, NewsStore

__all__ = [
    "CompanyAlias",
    "CompanyAliasStore",
    "EntityMatch",
    "NewsArticle",
    "NewsQueryPlanner",
    "NewsStore",
    "QuerySpec",
]
