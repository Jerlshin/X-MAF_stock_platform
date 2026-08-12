"""IndianAPI endpoint catalog and freshness policy.

Endpoint count is deliberately not an invariant; this catalog centralizes request
construction while parsers remain defensive about response envelopes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class EndpointSpec:
    name: str
    capability: str
    freshness: timedelta
    symbol_parameter: str | None = None
    uses_provider_id: bool = False


ENDPOINTS = {
    "quotes": EndpointSpec("nse_stock_batch_live_price", "screener_quotes", timedelta(minutes=2)),
    "single_quote": EndpointSpec("get_stock_data", "screener_quotes", timedelta(minutes=2), "stock_name"),
    "intraday": EndpointSpec("1D_intraday_data", "screener_quotes", timedelta(days=1), "stock_name"),
    "company": EndpointSpec("stock", "fundamentals", timedelta(days=1), "name"),
    "historical_stats": EndpointSpec("historical_stats", "fundamentals", timedelta(days=7), "stock_name"),
    "statement": EndpointSpec("statement", "fundamentals", timedelta(days=7), "stock_name"),
    "historical_series": EndpointSpec("historical_data", "fundamentals", timedelta(days=1), "stock_name"),
    "indices": EndpointSpec("indices", "regime_indices", timedelta(minutes=10)),
    "news": EndpointSpec("company_news", "company_evidence", timedelta(minutes=30), "stock_name"),
    "announcements": EndpointSpec("recent_announcements", "company_evidence", timedelta(minutes=30), "stock_name"),
    "actions": EndpointSpec("corporate_actions", "company_evidence", timedelta(days=1), "stock_name"),
    "concalls": EndpointSpec("concalls", "transcripts", timedelta(days=1), "stock_id", True),
    "documents": EndpointSpec("documents", "company_evidence", timedelta(days=1), "stock_id", True),
    "annual_reports": EndpointSpec("annual_reports", "company_evidence", timedelta(days=7), "stock_id", True),
    "ratings": EndpointSpec("credit_ratings", "company_evidence", timedelta(days=1), "stock_id", True),
    "forecasts": EndpointSpec("stock_forecasts", "fundamentals", timedelta(days=7), "stock_id", True),
    "targets": EndpointSpec("stock_target_price", "fundamentals", timedelta(days=7), "stock_id", True),
    "trending": EndpointSpec("trending", "market_movers", timedelta(minutes=10)),
    "most_active": EndpointSpec("NSE_most_active", "market_movers", timedelta(minutes=10)),
    "price_shockers": EndpointSpec("price_shockers", "market_movers", timedelta(minutes=10)),
    "week_52": EndpointSpec("fetch_52_week_high_low_data", "market_movers", timedelta(minutes=10)),
}

CAPABILITY_ENDPOINTS = {
    capability: tuple(key for key, item in ENDPOINTS.items() if item.capability == capability)
    for capability in sorted({item.capability for item in ENDPOINTS.values()})
}


__all__ = ["CAPABILITY_ENDPOINTS", "ENDPOINTS", "EndpointSpec"]
