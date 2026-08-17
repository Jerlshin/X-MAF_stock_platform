"""Deterministic EXA query pack; no arbitrary prompts enter scoring."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, timezone

from investment_research.data.reference.aliases import CompanyAlias


QUERY_VERSION = "exa-news-v2"
LEGACY_QUERY_VERSION = "exa-news-legacy-v1"

CORE_QUERY = "quarterly results earnings revenue profit"
SECONDARY_QUERIES = {
    "guidance_management": "guidance outlook management CEO CFO forecast",
    "orders_deals": "order contract deal acquisition partnership",
    "regulatory_legal": "regulatory investigation lawsuit penalty compliance",
    "analyst_actions": "analyst upgrade downgrade rating price target",
    "promoter_ownership": "promoter pledge stake shareholding bulk deal",
}


@dataclass(frozen=True)
class QuerySpec:
    query_class: str
    query_version: str
    query: str
    include_text: str | None
    user_location: str | None


class NewsQueryPlanner:
    """Plan core plus one stable rotating query class per ticker and UTC day."""

    def __init__(self, *, legacy_mode: bool = False):
        self.legacy_mode = bool(legacy_mode)

    @staticmethod
    def _utc_date(value: date | datetime | None) -> date:
        if value is None:
            return datetime.now(timezone.utc).date()
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).date()
        return value

    @classmethod
    def secondary_class(cls, ticker: str, market: str, day: date | datetime | None = None) -> str:
        resolved_day = cls._utc_date(day)
        classes = [
            "guidance_management",
            "orders_deals",
            "regulatory_legal",
            "analyst_actions",
        ]
        if str(market).upper() == "INDIA":
            classes.append("promoter_ownership")
        digest = hashlib.sha256(
            f"{ticker.strip().upper()}|{resolved_day.isoformat()}".encode("utf-8")
        ).digest()
        return classes[int.from_bytes(digest[:8], "big") % len(classes)]

    def plan(self, company: CompanyAlias, day: date | datetime | None = None) -> tuple[QuerySpec, ...]:
        symbol = company.ticker.removesuffix(".NS").removesuffix(".BO")
        location = "IN" if company.market == "INDIA" else None
        if self.legacy_mode:
            return (
                QuerySpec(
                    query_class="legacy",
                    query_version=LEGACY_QUERY_VERSION,
                    query=f"{symbol} stock earnings guidance filing company news",
                    include_text=None,
                    user_location=location,
                ),
            )

        include_text = (
            company.exa_entity_phrase
            if company.distinctiveness == "high" and company.exa_entity_phrase
            else None
        )
        secondary = self.secondary_class(company.ticker, company.market, day)
        return (
            QuerySpec(
                query_class="core",
                query_version=QUERY_VERSION,
                query=f'"{company.canonical_name}" {CORE_QUERY}',
                include_text=include_text,
                user_location=location,
            ),
            QuerySpec(
                query_class=secondary,
                query_version=QUERY_VERSION,
                query=f'"{company.canonical_name}" {SECONDARY_QUERIES[secondary]}',
                include_text=include_text,
                user_location=location,
            ),
        )
