"""Symbol-master sync coordinator.

The store already holds 3,469 NSE symbols recovered from bhavcopy history, but
none of them carries an ``indian_api_id``, so nothing can resolve a symbol to an
IndianAPI request. That makes this the blocking prerequisite for P3, P4 and P5.

Sync is therefore an *enrichment* pass, not a replacement: bhavcopy owns the
canonical symbol set and its exchange-filed ISINs, while IndianAPI contributes
the provider identifier, company name, sector, industry, BSE code and the name
aliases that news retrieval needs.

Two provider surfaces are tried in order:

1. ``/static/all_stocks.json`` — one call for the whole universe when available.
   Its live shape is unconfirmed, so the parser accepts several encodings.
2. ``/industry_search`` — verified against the OpenAPI document, but it takes a
   query term, so covering the universe means sweeping seed terms.

Everything is recorded through ``OperationsRepository`` so a later run can tell
what was attempted, what succeeded, and what is resting in cooldown.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Iterable, Sequence

from sqlalchemy import Engine, select

from investment_research.contracts.coverage import (
    BudgetExhaustedError,
    ItemStatus,
    ProviderDisabledError,
    ProviderError,
    RateLimitedError,
)
from investment_research.data.acquisition.india.indianapi_client import (
    PROVIDER_NAME,
    IndianApiClient,
)
from investment_research.data.acquisition.india.parsers.symbols import (
    merge_symbol_records,
    parse_all_stocks,
    parse_industry_search,
    unresolved_symbols,
)
from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import Symbol
from investment_research.data.store.records import SymbolRecord
from investment_research.data.store.repositories.operations import OperationsRepository
from investment_research.data.store.repositories.lineage import RawPayloadRepository
from investment_research.data.store.repositories.symbols import SymbolRepository


ALL_STOCKS_ENDPOINT = "static/all_stocks.json"
INDUSTRY_SEARCH_ENDPOINT = "industry_search"

#: Section 6.3 freshness policy: the symbol master is refreshed weekly.
SYMBOL_MASTER_MAX_AGE = timedelta(days=7)

#: Seed terms for the ``/industry_search`` sweep. Broad sector words rather than
#: single letters, because the endpoint matches industry and company names.
DEFAULT_SEARCH_TERMS: tuple[str, ...] = (
    "bank", "software", "pharmaceutical", "automobile", "cement", "steel",
    "power", "oil", "gas", "chemical", "textile", "finance", "insurance",
    "infrastructure", "telecom", "consumer", "retail", "metal", "paper",
    "hotel", "media", "logistics", "fertiliser", "sugar", "realty",
)


@dataclass
class SymbolSyncReport:
    """Outcome of one sync, in the shape the coverage report expects."""

    attempted: bool = False
    endpoint_used: str = ""
    provider_calls: int = 0
    parsed: int = 0
    inserted_or_updated: int = 0
    known_symbols: int = 0
    with_provider_id: int = 0
    unresolved: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    statuses: dict[str, ItemStatus] = field(default_factory=dict)
    skipped_reason: str = ""

    @property
    def coverage_percent(self) -> float:
        if not self.known_symbols:
            return 0.0
        return round(100.0 * self.with_provider_id / self.known_symbols, 2)

    def as_dict(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "endpoint_used": self.endpoint_used,
            "provider_calls": self.provider_calls,
            "parsed": self.parsed,
            "inserted_or_updated": self.inserted_or_updated,
            "known_symbols": self.known_symbols,
            "with_provider_id": self.with_provider_id,
            "coverage_percent": self.coverage_percent,
            "unresolved_sample": list(self.unresolved[:25]),
            "unresolved_total": len(self.unresolved),
            "warnings": list(self.warnings[:25]),
            "skipped_reason": self.skipped_reason,
            "statuses": {key: item.as_dict() for key, item in sorted(self.statuses.items())},
        }


def _known_symbols(engine: Engine) -> list[str]:
    with session_scope(engine) as session:
        return list(session.scalars(select(Symbol.symbol).order_by(Symbol.symbol)))


def _provider_id_count(engine: Engine) -> int:
    with session_scope(engine) as session:
        return len(list(session.scalars(select(Symbol.symbol).where(Symbol.indian_api_id.is_not(None)))))


def _symbols_without_provider_id(engine: Engine) -> tuple[str, ...]:
    """Symbols the provider has not described yet.

    Used when no sync ran this invocation (status/dry run). Reporting every known
    symbol there would imply zero coverage even when most rows are enriched.
    """

    with session_scope(engine) as session:
        return tuple(
            session.scalars(
                select(Symbol.symbol).where(Symbol.indian_api_id.is_(None)).order_by(Symbol.symbol)
            )
        )


def _existing_records(engine: Engine, symbols: Iterable[str]) -> dict[str, SymbolRecord]:
    repository = SymbolRepository(engine)
    found: dict[str, SymbolRecord] = {}
    for symbol in symbols:
        record = repository.resolve(symbol)
        if record is not None:
            found[record.symbol] = record
    return found


class SymbolSyncCoordinator:
    """Fetch a provider symbol directory and enrich the local symbol master."""

    def __init__(
        self,
        *,
        engine: Engine | None = None,
        client: IndianApiClient | None = None,
        symbols: SymbolRepository | None = None,
        operations: OperationsRepository | None = None,
    ) -> None:
        self.engine = engine or get_engine()
        self.client = client
        self.symbols = symbols or SymbolRepository(self.engine)
        self.operations = operations or OperationsRepository(self.engine)
        if self.client is not None and self.client.raw_payload_repository is None:
            self.client.raw_payload_repository = RawPayloadRepository(self.engine)

    # -- fetching --------------------------------------------------------

    def _fetch_directory(self, search_terms: Sequence[str]) -> tuple[str, list[SymbolRecord], list[str], int]:
        """Return (endpoint, records, warnings, provider_calls).

        ``/static/all_stocks.json`` is tried first because one call covering the
        universe is cheaper than a sweep. A failure there is not fatal — it falls
        through to the verified ``/industry_search`` path.
        """

        assert self.client is not None
        warnings: list[str] = []

        try:
            response = self.client.request(ALL_STOCKS_ENDPOINT)
            parsed = parse_all_stocks(response.payload)
            if parsed.records:
                return ALL_STOCKS_ENDPOINT, list(parsed.records), list(parsed.warnings), 1
            warnings.append(f"{ALL_STOCKS_ENDPOINT}: returned no usable entries; falling back to search")
        except (ProviderError, ProviderDisabledError) as exc:
            if isinstance(exc, (BudgetExhaustedError, RateLimitedError, ProviderDisabledError)):
                raise
            warnings.append(f"{ALL_STOCKS_ENDPOINT}: {type(exc).__name__}: {exc}")

        merged: dict[str, SymbolRecord] = {}
        calls = 1  # the all_stocks attempt above still consumed one
        for term in search_terms:
            try:
                response = self.client.request(INDUSTRY_SEARCH_ENDPOINT, params={"query": term})
            except (BudgetExhaustedError, RateLimitedError):
                warnings.append(f"{INDUSTRY_SEARCH_ENDPOINT}: stopped early at {term!r} (budget or rate limit)")
                break
            except ProviderError as exc:
                warnings.append(f"{INDUSTRY_SEARCH_ENDPOINT}[{term}]: {type(exc).__name__}: {exc}")
                continue
            calls += 1
            parsed = parse_industry_search(response.payload)
            warnings.extend(parsed.warnings)
            for record in parsed.records:
                current = merged.get(record.symbol)
                merged[record.symbol] = merge_symbol_records(current, record)

        return INDUSTRY_SEARCH_ENDPOINT, list(merged.values()), warnings, calls

    # -- entry point -----------------------------------------------------

    def sync(
        self,
        *,
        search_terms: Sequence[str] = DEFAULT_SEARCH_TERMS,
        force: bool = False,
        dry_run: bool = False,
    ) -> SymbolSyncReport:
        known = _known_symbols(self.engine)
        report = SymbolSyncReport(known_symbols=len(known))

        if dry_run or self.client is None or not self.client.available:
            report.with_provider_id = _provider_id_count(self.engine)
            report.unresolved = _symbols_without_provider_id(self.engine)
            report.skipped_reason = (
                "dry run" if dry_run else "IndianAPI unavailable (kill switch off or key missing)"
            )
            return report

        watermark = self.operations.watermark(PROVIDER_NAME, ALL_STOCKS_ENDPOINT)
        if watermark is not None and not force:
            if watermark.in_cooldown():
                report.skipped_reason = (
                    f"cooldown after {watermark.consecutive_failures} consecutive failures"
                )
                report.with_provider_id = _provider_id_count(self.engine)
                return report
            if watermark.is_fresh(SYMBOL_MASTER_MAX_AGE):
                report.skipped_reason = "symbol master is fresh; pass force=True to refresh anyway"
                report.with_provider_id = _provider_id_count(self.engine)
                return report

        report.attempted = True
        started = time.monotonic()
        try:
            endpoint, records, warnings, calls = self._fetch_directory(search_terms)
        except (ProviderDisabledError, BudgetExhaustedError, RateLimitedError) as exc:
            reason = f"{type(exc).__name__}: {exc}"
            self.operations.record_attempt(
                PROVIDER_NAME, ALL_STOCKS_ENDPOINT, status="error", reason=reason
            )
            self.operations.log_fetch(
                PROVIDER_NAME,
                ALL_STOCKS_ENDPOINT,
                status="error",
                duration_ms=(time.monotonic() - started) * 1000,
                error=reason,
            )
            report.skipped_reason = reason
            report.with_provider_id = _provider_id_count(self.engine)
            return report

        report.endpoint_used = endpoint
        report.provider_calls = calls
        report.parsed = len(records)
        report.warnings = tuple(warnings)

        # Enrich rather than overwrite: only symbols we already track are updated,
        # plus genuinely new listings the provider describes.
        existing = _existing_records(self.engine, (record.symbol for record in records))
        merged = [merge_symbol_records(existing.get(record.symbol), record) for record in records]
        report.inserted_or_updated = self.symbols.upsert(merged)

        report.unresolved = unresolved_symbols(known, records)
        report.with_provider_id = _provider_id_count(self.engine)
        status = "loaded" if records else "empty"
        report.statuses[endpoint] = ItemStatus(
            status=status,
            source=PROVIDER_NAME,
            record_count=len(records),
            provider_calls=calls,
            reason="" if records else "provider directory returned no usable entries",
        )

        self.operations.record_attempt(PROVIDER_NAME, ALL_STOCKS_ENDPOINT, status=status)
        self.operations.log_fetch(
            PROVIDER_NAME,
            endpoint,
            status=status,
            duration_ms=(time.monotonic() - started) * 1000,
            returned_count=len(records),
            accepted_count=report.inserted_or_updated,
            provider_calls=calls,
            warnings=warnings,
        )
        return report


def sync_symbols(
    *,
    engine: Engine | None = None,
    client: IndianApiClient | None = None,
    search_terms: Sequence[str] = DEFAULT_SEARCH_TERMS,
    force: bool = False,
    dry_run: bool = False,
) -> SymbolSyncReport:
    """Convenience wrapper used by the CLI and by tests."""

    coordinator = SymbolSyncCoordinator(engine=engine, client=client)
    return coordinator.sync(search_terms=search_terms, force=force, dry_run=dry_run)


__all__ = [
    "ALL_STOCKS_ENDPOINT",
    "DEFAULT_SEARCH_TERMS",
    "INDUSTRY_SEARCH_ENDPOINT",
    "SYMBOL_MASTER_MAX_AGE",
    "SymbolSyncCoordinator",
    "SymbolSyncReport",
    "sync_symbols",
]
