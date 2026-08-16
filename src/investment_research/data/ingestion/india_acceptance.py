"""Explicit, bounded live capability probe for IndianAPI acceptance gates."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from investment_research.contracts.coverage import ProviderError
from investment_research.data.acquisition.india.indianapi_endpoints import ENDPOINTS
from investment_research.data.acquisition.india.parsers.normalized import parse_live_quotes
from investment_research.data.store.repositories import SymbolRepository


ACCEPTANCE_ENDPOINTS = (
    "company", "historical_stats", "statement", "historical_series", "indices",
    "news", "announcements", "actions", "concalls", "documents", "annual_reports",
    "ratings", "forecasts", "targets", "trending", "most_active", "price_shockers", "week_52",
)


def summarize_payload(payload: Any) -> dict[str, Any]:
    """Describe response shape without copying full provider values."""

    counts: Counter[str] = Counter()
    list_lengths: list[int] = []

    def visit(value: Any) -> None:
        if value is None:
            counts["null"] += 1
        elif isinstance(value, Mapping):
            counts["object"] += 1
            for nested in value.values(): visit(nested)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            counts["array"] += 1; list_lengths.append(len(value))
            for nested in value: visit(nested)
        elif isinstance(value, bool): counts["boolean"] += 1
        elif isinstance(value, (int, float)): counts["number"] += 1
        else: counts["string"] += 1

    visit(payload)
    return {
        "root_type": "object" if isinstance(payload, Mapping) else "array" if isinstance(payload, list) else type(payload).__name__,
        "top_level_fields": sorted(str(key) for key in payload) if isinstance(payload, Mapping) else [],
        "node_counts": dict(sorted(counts.items())),
        "list_count": len(list_lengths), "largest_list": max(list_lengths, default=0),
    }


def _usage_total(payload: Any) -> int | None:
    if not isinstance(payload, Mapping): return None
    for key in ("total_requests", "requests", "used"):
        try: return int(payload[key])
        except (KeyError, TypeError, ValueError): continue
    return None


def run_live_acceptance(
    *,
    client,
    engine,
    batch_symbols: list[str],
    evidence_symbol: str,
    endpoint_keys: Sequence[str] = ACCEPTANCE_ENDPOINTS,
) -> dict[str, Any]:
    """Consume a bounded, caller-approved set of live requests and report shapes."""

    symbols = tuple(dict.fromkeys(value.strip().upper().removesuffix(".NS") for value in batch_symbols if value.strip()))
    if not symbols:
        raise ValueError("at least one batch symbol is required")
    subject = evidence_symbol.strip().upper().removesuffix(".NS")
    directory = SymbolRepository(engine)
    subject_row = directory.resolve(subject)
    results: dict[str, Any] = {}
    usage_before = usage_after = None
    try:
        usage_before = client.usage().payload
    except ProviderError as exc:
        results["usage_before"] = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}

    quote_response = client.request(
        ENDPOINTS["quotes"].name, method="POST", json_body={"stock_names": list(symbols)},
    )
    quotes = parse_live_quotes(
        quote_response.payload, fetched_at=quote_response.fetched_at,
        raw_payload_id=quote_response.raw_payload_id,
    )
    results["quotes"] = {
        "status": "loaded", "requested_symbols": len(symbols), "parsed_symbols": len(quotes.records),
        "shape": summarize_payload(quote_response.payload), "raw_payload_id": quote_response.raw_payload_id,
        "close_ltp_observations": [
            {"symbol": row.symbol, "provider_close": row.provider_close, "ltp": row.ltp,
             "observed_at": row.observed_at.isoformat()}
            for row in quotes.records
        ],
    }

    for endpoint_key in endpoint_keys:
        spec = ENDPOINTS[endpoint_key]
        params: dict[str, Any] = {}
        if spec.symbol_parameter:
            identifier = subject_row.indian_api_id if spec.uses_provider_id and subject_row else subject
            if not identifier:
                results[endpoint_key] = {"status": "skipped", "reason": "provider identifier unavailable"}
                continue
            params[spec.symbol_parameter] = identifier
        try:
            response = client.request(spec.name, params=params)
            results[endpoint_key] = {
                "status": "loaded", "status_code": response.status_code,
                "shape": summarize_payload(response.payload), "raw_payload_id": response.raw_payload_id,
            }
        except ProviderError as exc:
            results[endpoint_key] = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}

    try:
        usage_after = client.usage().payload
    except ProviderError as exc:
        results["usage_after"] = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}
    before_total, after_total = _usage_total(usage_before), _usage_total(usage_after)
    return {
        "executed_at": datetime.now(timezone.utc).isoformat(),
        "batch_symbols": list(symbols), "evidence_symbol": subject,
        "results": results,
        "usage_before": usage_before if isinstance(usage_before, Mapping) else None,
        "usage_after": usage_after if isinstance(usage_after, Mapping) else None,
        "usage_delta": after_total - before_total if before_total is not None and after_total is not None else None,
        "key_material_included": False,
    }


__all__ = ["ACCEPTANCE_ENDPOINTS", "run_live_acceptance", "summarize_payload"]
