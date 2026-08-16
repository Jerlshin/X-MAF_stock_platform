"""Pre-graph India ingestion coordinator.

Only this layer performs provider I/O. All downstream adapters read detached
repository records, and historical/cache-only runs never construct a client.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from sqlalchemy import Engine

from investment_research.platform.settings.india_provider import IndiaDataSettings, load_india_data_settings
from investment_research.platform.settings.storage import load_storage_settings
from investment_research.data.ingestion.coverage import IndiaCoverageReport, validate_requirements
from investment_research.data.ingestion.quality import audit_bar_records
from investment_research.contracts.coverage import BudgetExhaustedError, ItemStatus, ProviderError
from investment_research.data.acquisition.india.indianapi_client import IndianApiClient, PROVIDER_NAME
from investment_research.data.acquisition.india.indianapi_endpoints import ENDPOINTS
from investment_research.data.acquisition.india.nse_indices import NseIndexHistoryProvider
from investment_research.data.acquisition.india.parsers.normalized import (
    CompanyBundle,
    parse_analyst,
    parse_company,
    parse_evidence,
    parse_historical_series,
    parse_historical_stats,
    parse_indices,
    parse_live_quotes,
    parse_movers,
)
from investment_research.data.acquisition.india.parsers.nse_indices import parse_nse_index_history
from investment_research.data.acquisition.india.parsers.rbi_macro import parse_rbi_macro
from investment_research.data.acquisition.india.rbi_dbie import RbiDbieProvider
from investment_research.data.store.base import ensure_utc, utc_now
from investment_research.data.store.engine import get_engine
from investment_research.data.store.records import PriceBarRecord, SymbolRecord
from investment_research.data.store.repositories import (
    CompanyRepository,
    EvidenceRepository,
    IngestionLeaseRepository,
    MarketRepository,
    OperationsRepository,
    PriceRepository,
    QuoteRepository,
    RawPayloadRepository,
    ScreenerRepository,
    SymbolRepository,
)


LEASE_NAME = "india-ingestion"
LEASE_TTL = timedelta(minutes=20)
IST = ZoneInfo("Asia/Kolkata")


def _canonical_symbols(symbols: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(value).strip().upper().removesuffix(".NS") for value in symbols if str(value).strip()))


def _horizon_start(as_of: datetime, horizon: str) -> datetime:
    days = {"short_term": 120, "medium_term": 370, "long_term": 5 * 366}.get(horizon, 5 * 366)
    return as_of - timedelta(days=days)


class IndiaIngestionCoordinator:
    def __init__(
        self,
        *,
        engine: Engine | None = None,
        client: IndianApiClient | None = None,
        settings: IndiaDataSettings | None = None,
        nse_index_provider: NseIndexHistoryProvider | Any | None = None,
        rbi_macro_provider: RbiDbieProvider | Any | None = None,
        rbi_source_locator: Any | None = None,
        raw_payload_root: str | Path | None = None,
    ) -> None:
        self.engine = engine or get_engine()
        self.settings = settings or (client.settings if client is not None else load_india_data_settings())
        self.client = client
        self.nse_index_provider = nse_index_provider or NseIndexHistoryProvider(
            timeout_seconds=self.settings.timeout_seconds,
        )
        self.rbi_macro_provider = rbi_macro_provider
        if self.rbi_macro_provider is None and self.settings.rbi_macro_url:
            self.rbi_macro_provider = RbiDbieProvider(
                self.settings.rbi_macro_url,
                timeout_seconds=self.settings.timeout_seconds,
            )
        self.rbi_source_locator = rbi_source_locator
        self.raw_payload_root = Path(
            raw_payload_root
            or getattr(getattr(client, "storage", None), "raw_payload_root", "")
            or load_storage_settings().raw_payload_root
        ).expanduser().resolve()
        if self.client is not None and self.client.raw_payload_repository is None:
            self.client.raw_payload_repository = RawPayloadRepository(self.engine)
        self.raw_payloads = RawPayloadRepository(self.engine)
        self.symbols = SymbolRepository(self.engine)
        self.prices = PriceRepository(self.engine)
        self.quotes = QuoteRepository(self.engine)
        self.company = CompanyRepository(self.engine)
        self.evidence = EvidenceRepository(self.engine)
        self.market = MarketRepository(self.engine)
        self.screener = ScreenerRepository(self.engine)
        self.operations = OperationsRepository(self.engine)
        self.leases = IngestionLeaseRepository(self.engine)

    def _ensure_symbols(self, symbols: tuple[str, ...]) -> None:
        missing = [symbol for symbol in symbols if self.symbols.resolve(symbol) is None]
        if missing:
            self.symbols.upsert(SymbolRecord(symbol=item, nse_symbol=item, aliases=(f"{item}.NS",)) for item in missing)

    def _request(self, endpoint_key: str, *, scope: str, params: dict[str, Any] | None = None,
                 json_body: Any = None, method: str = "GET"):
        assert self.client is not None
        spec = ENDPOINTS[endpoint_key]
        started = utc_now()
        try:
            response = self.client.request(spec.name, params=params, json_body=json_body, method=method)
        except ProviderError as exc:
            reason = f"{type(exc).__name__}: {exc}"
            self.operations.record_attempt(PROVIDER_NAME, spec.name, scope_key=scope, status="error", reason=reason)
            self.operations.log_fetch(
                PROVIDER_NAME,
                spec.name,
                scope_key=scope,
                status="error",
                duration_ms=(utc_now() - started).total_seconds() * 1000,
                provider_calls=1,
                error=reason,
            )
            raise
        self.operations.record_attempt(PROVIDER_NAME, spec.name, scope_key=scope, status="loaded")
        self.operations.log_fetch(
            PROVIDER_NAME, spec.name, scope_key=scope, status="loaded",
            duration_ms=(utc_now() - started).total_seconds() * 1000,
            provider_calls=1, raw_payload_id=response.raw_payload_id,
        )
        return response

    def _provider_identifier(self, symbol: str, *, provider_id: bool) -> str:
        record = self.symbols.resolve(symbol)
        if provider_id:
            if record is None or not record.indian_api_id:
                raise ValueError(f"{symbol} has no IndianAPI provider identifier")
            return record.indian_api_id
        return symbol

    def _fresh(self, endpoint_key: str, scope: str) -> bool:
        spec = ENDPOINTS[endpoint_key]
        watermark = self.operations.watermark(PROVIDER_NAME, spec.name, scope)
        return bool(watermark and watermark.is_fresh(spec.freshness) and not watermark.in_cooldown())

    def pending_company_refreshes(self, symbols: Iterable[str]) -> int:
        """Return core company calls still needed for the supplied universe."""

        return sum(1 for symbol in _canonical_symbols(symbols) if not self._fresh("company", symbol))

    def _persist_external_raw(
        self,
        *,
        provider: str,
        endpoint: str,
        request_identity: str,
        content: bytes,
        fetched_at: datetime,
        content_type: str,
        suffix: str,
    ) -> str:
        """Persist non-IndianAPI bytes before parsing and return lineage id."""

        request_digest = hashlib.sha256(request_identity.encode("utf-8")).hexdigest()
        response_digest = hashlib.sha256(content).hexdigest()
        directory = self.raw_payload_root / provider / endpoint
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{response_digest}.{suffix.lstrip('.')}"
        if not path.exists():
            path.write_bytes(content)
        return self.raw_payloads.record(
            provider=provider,
            endpoint=endpoint,
            request_hash=request_digest,
            response_hash=response_digest,
            response_path=path,
            fetched_at=ensure_utc(fetched_at),
            http_status=200,
            content_type=content_type,
        )

    def _refresh_nse_index_history(self, as_of: datetime) -> tuple[int, int, list[str]]:
        """Backfill missing completed NIFTY/VIX sessions, newest first."""

        endpoint = "daily_index_close"
        start_date = (as_of - timedelta(days=self.settings.nse_index_backfill_days)).date()
        # Never turn an intraday snapshot into a completed daily bar. NSE's
        # official archive is consumed through the previous calendar day.
        end_date = as_of.astimezone(IST).date() - timedelta(days=1)
        if end_date < start_date:
            return 0, 0, []
        start_dt = datetime.combine(start_date, time.min, tzinfo=timezone.utc)
        end_dt = datetime.combine(end_date, time.max, tzinfo=timezone.utc)
        existing = {
            code: {
                row.session_date
                for row in self.market.daily_index_bars(code, start_dt, end_dt, known_by=utc_now())
            }
            for code in ("NIFTY 50", "INDIA VIX")
        }
        candidates: list[date] = []
        cursor = end_date
        while cursor >= start_date:
            if cursor.weekday() < 5 and any(cursor not in dates for dates in existing.values()):
                watermark = self.operations.watermark("nse_indices", endpoint, cursor.isoformat())
                if not (watermark and watermark.is_fresh(timedelta(hours=24))):
                    candidates.append(cursor)
            cursor -= timedelta(days=1)

        calls = accepted = 0
        warnings: list[str] = []
        for session_date in candidates[: self.settings.nse_index_max_calls_per_run]:
            scope = session_date.isoformat()
            started = utc_now()
            calls += 1
            try:
                payload = self.nse_index_provider.fetch_day(session_date)
                if payload is None:
                    reason = "official NSE daily index archive unavailable (holiday or not published)"
                    self.operations.record_attempt("nse_indices", endpoint, scope_key=scope, status="empty", reason=reason)
                    self.operations.log_fetch(
                        "nse_indices", endpoint, scope_key=scope, status="empty",
                        duration_ms=(utc_now() - started).total_seconds() * 1000,
                        provider_calls=1, warnings=(reason,),
                    )
                    continue
                raw_id = self._persist_external_raw(
                    provider="nse_indices", endpoint=endpoint,
                    request_identity=payload.url, content=payload.content,
                    fetched_at=payload.fetched_at, content_type="text/csv", suffix="csv",
                )
                records, observed = parse_nse_index_history(
                    payload.content, fetched_at=payload.fetched_at, raw_payload_id=raw_id,
                )
                changed = self.market.upsert_index_bars(records)
                accepted += changed
                warnings.extend(observed)
                status = "loaded" if records else "error"
                reason = "" if records else "archive did not contain supported NIFTY 50/INDIA VIX rows"
                self.operations.record_attempt(
                    "nse_indices", endpoint, scope_key=scope, status=status, reason=reason,
                    last_complete_at=datetime.combine(session_date, time.min, tzinfo=timezone.utc) if records else None,
                )
                self.operations.log_fetch(
                    "nse_indices", endpoint, scope_key=scope, status=status,
                    duration_ms=(utc_now() - started).total_seconds() * 1000,
                    returned_count=len(records), accepted_count=changed, provider_calls=1,
                    warnings=observed, error=reason, raw_payload_id=raw_id,
                )
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                warnings.append(f"nse_indices[{scope}]: {reason}")
                self.operations.record_attempt(
                    "nse_indices", endpoint, scope_key=scope, status="error", reason=reason,
                )
                self.operations.log_fetch(
                    "nse_indices", endpoint, scope_key=scope, status="error",
                    duration_ms=(utc_now() - started).total_seconds() * 1000,
                    provider_calls=1, error=reason,
                )
        return calls, accepted, warnings

    def _resolve_rbi_macro_provider(self) -> tuple[int, list[str]]:
        if self.rbi_macro_provider is not None:
            return 0, []
        if not self.settings.supplementary_exa_enabled:
            return 0, ["rbi_macro: set INDIA_RBI_MACRO_URL to one official RBI/DBIE export"]
        started = utc_now()
        try:
            if self.rbi_source_locator is None:
                from investment_research.data.ingestion.rbi_source_discovery import ExaRbiSourceLocator

                # Inspect a small bounded result set because the first result is
                # commonly the DBIE HTML shell. Only the first valid direct
                # official export is accepted and downloaded.
                self.rbi_source_locator = ExaRbiSourceLocator(max_results=5)
            candidates = self.rbi_source_locator.locate(now=utc_now())
            if not candidates:
                reason = "Exa found no direct official data.rbi.org.in macro-export candidate"
                self.operations.record_attempt("exa", "rbi_source_discovery", status="empty", reason=reason)
                self.operations.log_fetch(
                    "exa", "rbi_source_discovery", status="empty", provider_calls=1,
                    duration_ms=(utc_now() - started).total_seconds() * 1000, warnings=(reason,),
                )
                return 1, [f"rbi_macro: {reason}"]
            candidate = candidates[0]
            self.rbi_macro_provider = RbiDbieProvider(
                candidate.url, timeout_seconds=self.settings.timeout_seconds,
            )
            self.operations.record_attempt("exa", "rbi_source_discovery", status="loaded")
            self.operations.log_fetch(
                "exa", "rbi_source_discovery", status="loaded", provider_calls=1,
                duration_ms=(utc_now() - started).total_seconds() * 1000,
                returned_count=len(candidates), accepted_count=1,
            )
            return 1, []
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            self.operations.record_attempt("exa", "rbi_source_discovery", status="error", reason=reason)
            self.operations.log_fetch(
                "exa", "rbi_source_discovery", status="error", provider_calls=1,
                duration_ms=(utc_now() - started).total_seconds() * 1000, error=reason,
            )
            return 1, [f"rbi_macro discovery: {reason}"]

    def _refresh_rbi_macro(self) -> tuple[int, int, list[str]]:
        endpoint = "dbie_macro_export"
        watermark = self.operations.watermark("rbi_dbie", endpoint, "*")
        if watermark and watermark.is_fresh(timedelta(hours=self.settings.rbi_macro_refresh_hours)):
            return 0, 0, []
        discovery_calls, warnings = self._resolve_rbi_macro_provider()
        if self.rbi_macro_provider is None:
            return discovery_calls, 0, warnings
        started = utc_now()
        try:
            payload = self.rbi_macro_provider.fetch()
            suffix = "xlsx" if "spreadsheet" in payload.content_type or payload.content.startswith(b"PK") else "csv"
            raw_id = self._persist_external_raw(
                provider="rbi_dbie", endpoint=endpoint,
                request_identity=payload.url, content=payload.content,
                fetched_at=payload.fetched_at, content_type=payload.content_type, suffix=suffix,
            )
            records, observed = parse_rbi_macro(
                payload.content, fetched_at=payload.fetched_at,
                content_type=payload.content_type, raw_payload_id=raw_id,
            )
            changed = self.market.upsert_macro(records)
            warnings.extend(observed)
            status = "loaded" if records else "error"
            reason = "" if records else "RBI export contained no usable canonical macro observations"
            last_complete = max((item.observed_at for item in records), default=None)
            self.operations.record_attempt(
                "rbi_dbie", endpoint, status=status, reason=reason, last_complete_at=last_complete,
            )
            self.operations.log_fetch(
                "rbi_dbie", endpoint, status=status,
                duration_ms=(utc_now() - started).total_seconds() * 1000,
                returned_count=len(records), accepted_count=changed, provider_calls=1,
                warnings=observed, error=reason, raw_payload_id=raw_id,
            )
            return discovery_calls + 1, changed, warnings
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            warnings.append(f"rbi_macro: {reason}")
            self.operations.record_attempt("rbi_dbie", endpoint, status="error", reason=reason)
            self.operations.log_fetch(
                "rbi_dbie", endpoint, status="error",
                duration_ms=(utc_now() - started).total_seconds() * 1000,
                provider_calls=1, error=reason,
            )
            return discovery_calls + 1, 0, warnings

    def _persist_bundle(self, bundle: CompanyBundle) -> int:
        return (
            self.company.upsert_snapshots(bundle.snapshots)
            + self.company.upsert_financial_periods(bundle.financial_periods)
            + self.company.upsert_shareholding(bundle.shareholding)
            + self.evidence.upsert(bundle.evidence)
            + self.company.upsert_analyst(bundle.analyst)
        )

    def _refresh_company(self, symbol: str, *, include_stats: bool, include_series: bool) -> tuple[int, int, list[str]]:
        calls = accepted = 0
        warnings: list[str] = []
        bundle = CompanyBundle()
        if not self._fresh("company", symbol):
            response = self._request("company", scope=symbol, params={"name": symbol}); calls += 1
            bundle = parse_company(response.payload, symbol=symbol, fetched_at=response.fetched_at, raw_payload_id=response.raw_payload_id)
            accepted += self._persist_bundle(bundle); warnings.extend(bundle.warnings)
        snapshot = bundle.snapshots[0] if bundle.snapshots else None
        if snapshot is not None:
            current = self.symbols.resolve(symbol)
            if current is not None:
                profile = snapshot.profile
                sector = profile.get("mgSector") or profile.get("sector") or current.sector
                industry = profile.get("mgIndustry") or profile.get("industry") or current.industry
                company_name = profile.get("companyName") or current.company_name
                self.symbols.upsert([SymbolRecord(**{
                    **current.__dict__, "sector": sector, "industry": industry, "company_name": company_name,
                })])
        if include_stats and not self._fresh("historical_stats", symbol):
            calls += 1
            try:
                response = self._request(
                    "historical_stats",
                    scope=symbol,
                    params={"stock_name": symbol},
                )
            except ProviderError as exc:
                warnings.append(f"historical_stats: {type(exc).__name__}: {exc}")
            else:
                stats = parse_historical_stats(
                    response.payload,
                    symbol=symbol,
                    fetched_at=response.fetched_at,
                    raw_payload_id=response.raw_payload_id,
                )
                accepted += self._persist_bundle(stats)
                warnings.extend(stats.warnings)
        if include_series and not self._fresh("historical_series", symbol):
            calls += 1
            try:
                response = self._request(
                    "historical_series",
                    scope=symbol,
                    params={"stock_name": symbol, "period": "1yr"},
                )
            except ProviderError as exc:
                warnings.append(f"historical_data: {type(exc).__name__}: {exc}")
            else:
                series = parse_historical_series(
                    response.payload,
                    symbol=symbol,
                    fetched_at=response.fetched_at,
                    raw_payload_id=response.raw_payload_id,
                )
                accepted += self.company.upsert_series(series.records)
                warnings.extend(series.warnings)
        return calls, accepted, warnings

    def _refresh_evidence(self, symbol: str, *, transcripts_only: bool = False) -> tuple[int, int, list[str]]:
        calls = accepted = 0
        warnings: list[str] = []
        endpoints = (("concalls", "transcript"),) if transcripts_only else (
            ("news", "news"), ("announcements", "announcement"),
            ("actions", "corporate_action"), ("documents", "document"),
            ("annual_reports", "document"), ("ratings", "credit_rating"),
        )
        for endpoint_key, kind in endpoints:
            spec = ENDPOINTS[endpoint_key]
            if self._fresh(endpoint_key, symbol):
                continue
            try:
                identifier = self._provider_identifier(symbol, provider_id=spec.uses_provider_id)
            except ValueError as exc:
                warnings.append(str(exc)); continue
            try:
                response = self._request(endpoint_key, scope=symbol, params={spec.symbol_parameter: identifier})
            except ProviderError as exc:
                warnings.append(f"{spec.name}: {type(exc).__name__}: {exc}"); continue
            calls += 1
            parsed = parse_evidence(
                response.payload, symbol=symbol, kind=kind,
                fetched_at=response.fetched_at, raw_payload_id=response.raw_payload_id,
            )
            accepted += self.evidence.upsert(parsed.records); warnings.extend(parsed.warnings)
        return calls, accepted, warnings

    def _refresh_analyst(self, symbol: str) -> tuple[int, int, list[str]]:
        calls = accepted = 0
        warnings: list[str] = []
        for endpoint_key, measure in (("forecasts", "forecast"), ("targets", "target_price")):
            spec = ENDPOINTS[endpoint_key]
            if self._fresh(endpoint_key, symbol):
                continue
            try:
                identifier = self._provider_identifier(symbol, provider_id=True)
            except ValueError as exc:
                warnings.append(str(exc)); continue
            try:
                response = self._request(endpoint_key, scope=symbol, params={spec.symbol_parameter: identifier})
            except ProviderError as exc:
                warnings.append(f"{spec.name}: {type(exc).__name__}: {exc}"); continue
            calls += 1
            parsed = parse_analyst(response.payload, symbol=symbol, measure=measure, fetched_at=response.fetched_at,
                                   raw_payload_id=response.raw_payload_id)
            accepted += self.company.upsert_analyst(parsed.records); warnings.extend(parsed.warnings)
        return calls, accepted, warnings

    def _refresh_quotes(self, symbols: tuple[str, ...]) -> tuple[int, int, list[str]]:
        calls = accepted = 0
        warnings: list[str] = []
        size = max(1, self.settings.batch_size)
        for offset in range(0, len(symbols), size):
            batch = symbols[offset:offset + size]
            scope = ",".join(batch)
            if self._fresh("quotes", scope):
                continue
            response = self._request(
                "quotes", scope=scope, method="POST", json_body={"stock_names": list(batch)},
            )
            calls += 1
            parsed = parse_live_quotes(response.payload, fetched_at=response.fetched_at, raw_payload_id=response.raw_payload_id)
            accepted += self.quotes.upsert(parsed.records); warnings.extend(parsed.warnings)
        return calls, accepted, warnings

    def _maybe_provisional_bars(self, symbols: tuple[str, ...], as_of: datetime) -> tuple[int, int]:
        if not self.settings.post_close_ltp_verified:
            return 0, 0
        local = as_of.astimezone(IST)
        cutoff = datetime.combine(local.date(), time(15, 30), tzinfo=IST) + timedelta(minutes=self.settings.post_close_buffer_minutes)
        if local < cutoff:
            return 0, 0
        quotes = self.quotes.latest_quotes(symbols, known_by=as_of)
        candidates: list[PriceBarRecord] = []
        for quote in quotes:
            if None in (quote.open, quote.high, quote.low, quote.ltp):
                continue
            candidates.append(PriceBarRecord(
                symbol=quote.symbol, interval="1d",
                bar_at=datetime(local.year, local.month, local.day, tzinfo=timezone.utc),
                open=float(quote.open), high=max(float(quote.high), float(quote.open), float(quote.ltp)),
                low=min(float(quote.low), float(quote.open), float(quote.ltp)), close=float(quote.ltp),
                previous_close=quote.provider_close, volume=quote.volume,
                source="indianapi_post_close", source_record_id=quote.source_record_id,
                fetched_at=quote.fetched_at, available_at=quote.available_at,
                raw_payload_id=quote.raw_payload_id, parser_version=quote.parser_version,
                ohlc_source_rank=50, volume_source_rank=50, is_provisional=True,
            ))
        accepted, quarantined = audit_bar_records(candidates, operations=self.operations)
        summary = self.prices.upsert_bars(accepted)
        return summary.inserted + summary.updated, quarantined

    def _cached_status(self, requirement: str, symbol: str, as_of: datetime, horizon: str) -> ItemStatus:
        if requirement == "daily_bars":
            rows = self.prices.bars([symbol], "1d", _horizon_start(as_of, horizon), as_of, as_of=as_of)
            return ItemStatus(status="loaded" if rows else "empty", source="india_store", record_count=len(rows))
        if requirement == "fundamentals":
            row = self.company.latest_snapshot(symbol, known_by=as_of)
            return ItemStatus(status="loaded" if row else "empty", source="india_store", record_count=int(row is not None),
                              last_complete_at=row.observed_at if row else None)
        if requirement == "ownership":
            rows = self.company.shareholding(symbol, known_by=as_of)
            return ItemStatus(status="loaded" if rows else "empty", source="india_store", record_count=len(rows))
        if requirement in {"company_evidence", "transcripts"}:
            rows = self.evidence.signals(symbol, as_of - timedelta(days=30), as_of, known_by=as_of)
            if requirement == "transcripts": rows = [row for row in rows if row.kind == "transcript"]
            return ItemStatus(status="loaded" if rows else "empty", source="india_store", record_count=len(rows))
        if requirement == "screener_quotes":
            rows = self.quotes.latest_quotes([symbol], known_by=as_of)
            return ItemStatus(status="loaded" if rows else "empty", source="india_store", record_count=len(rows),
                              last_complete_at=rows[0].observed_at if rows else None)
        return ItemStatus(status="skipped", source="india_store", reason="resource is market-wide")

    def _cached_market_status(self, requirement: str, as_of: datetime) -> ItemStatus:
        if requirement == "regime_indices":
            start = as_of - timedelta(days=370)
            benchmark = self.market.daily_index_bars("NIFTY 50", start, as_of, known_by=as_of)
            volatility = self.market.daily_index_bars("INDIA VIX", start, as_of, known_by=as_of)
            source = "nse_indices"
            # Compatibility for databases populated before daily index bars
            # were introduced. This remains cache-only and is never promoted to
            # the preferred production source.
            if not benchmark:
                for code in ("NIFTY 50", "NIFTY50", "NIFTY"):
                    benchmark = self.market.index_history(code, start, as_of, known_by=as_of)
                    if benchmark:
                        break
                source = "india_store_legacy_levels"
            if not volatility:
                for code in ("INDIA VIX", "INDIAVIX"):
                    volatility = self.market.index_history(code, start, as_of, known_by=as_of)
                    if volatility:
                        break
                source = "india_store_legacy_levels"
            count = len(benchmark) + len(volatility)
            complete = len(benchmark) >= 126 and len(volatility) >= 126
            return ItemStatus(
                status="loaded" if complete else "empty", source=source,
                record_count=count,
                reason=(
                    "at least 126 completed observations for NIFTY 50 and INDIA VIX"
                    if complete else "NIFTY/VIX history incomplete; each series requires at least 126 observations"
                ),
            )
        if requirement == "regime_macro":
            start = as_of - timedelta(days=550)
            codes = ("RBI_POLICY_REPO_RATE", "INDIA_GSEC_2Y_YIELD", "INDIA_GSEC_10Y_YIELD")
            rows = self.market.macro_series(codes, start, as_of, known_by=as_of)
            by_code = {code: [row for row in rows if row.series_code == code] for code in codes}
            repo = by_code["RBI_POLICY_REPO_RATE"]
            repo_span = (repo[-1].observed_at - repo[0].observed_at) if len(repo) >= 2 else timedelta(0)
            complete = (
                len(repo) >= 2
                and repo_span >= timedelta(days=150)
                and bool(by_code["INDIA_GSEC_2Y_YIELD"])
                and bool(by_code["INDIA_GSEC_10Y_YIELD"])
            )
            return ItemStatus(
                status="loaded" if complete else "empty",
                source="rbi_dbie",
                record_count=len(rows),
                reason=(
                    "repo-rate history and exact 2Y/10Y sovereign curve present"
                    if complete else "RBI repo history or exact 2Y/10Y sovereign curve is incomplete"
                ),
                last_complete_at=max((row.observed_at for row in rows), default=None),
            )
        if requirement == "market_movers":
            rows = self.market.movers(as_of - timedelta(days=1), as_of, known_by=as_of)
            return ItemStatus(
                status="loaded" if rows else "empty", source="india_store", record_count=len(rows),
            )
        return ItemStatus(status="skipped", source="india_store", reason="unknown market-wide resource")

    def ensure_coverage(
        self,
        symbols: list[str],
        as_of: datetime,
        horizon: str,
        requirements: set[str],
        refresh: bool,
        *,
        core_fundamentals_only: bool = False,
    ) -> IndiaCoverageReport:
        canonical = _canonical_symbols(symbols)
        required = validate_requirements(requirements)
        boundary = ensure_utc(as_of)
        self._ensure_symbols(canonical)
        today = utc_now().date()
        current_run = boundary.date() >= today
        indianapi_available = bool(self.client is not None and self.client.available)
        indianapi_requirements = {
            "fundamentals", "ownership", "company_evidence", "transcripts",
            "screener_quotes", "market_movers",
        }
        indianapi_requested = bool(set(required) & indianapi_requirements)
        nse_requested = "regime_indices" in required and self.nse_index_provider is not None
        rbi_requested = "regime_macro" in required and (
            self.rbi_macro_provider is not None or self.settings.supplementary_exa_enabled
        )
        indianapi_permitted = bool(refresh and current_run and indianapi_available)
        permitted = bool(
            refresh and current_run and (
                (indianapi_requested and indianapi_available) or nse_requested or rbi_requested
            )
        )
        report = IndiaCoverageReport(
            symbols=canonical, as_of=boundary, horizon=horizon, requirements=required,
            refresh_requested=refresh, refresh_permitted=permitted,
        )
        calls_by_requirement = {requirement: 0 for requirement in required}
        warnings: list[str] = []
        budget_exhausted_reason = ""
        if refresh and not permitted:
            report.skipped_reason = (
                "historical as_of is cache-only" if not current_run
                else "no enabled provider can refresh the requested India resources"
            )
        elif permitted and indianapi_requested and not indianapi_available:
            warnings.append("IndianAPI resources stayed cache-only because the provider is unavailable")

        holder = str(uuid.uuid4())
        if permitted and not self.leases.acquire(LEASE_NAME, holder, ttl=LEASE_TTL, now=utc_now()):
            permitted = False
            report.refresh_permitted = False
            report.skipped_reason = "another ingestion writer holds the lease"
        if permitted:
            report.run_id = self.operations.start_run(mode="coverage", requested_symbols=canonical)

        try:
            if permitted:
                if "screener_quotes" in required and indianapi_permitted:
                    calls, _accepted, observed = self._refresh_quotes(canonical)
                    report.provider_calls += calls; warnings.extend(observed)
                    _inserted, quarantined = self._maybe_provisional_bars(canonical, utc_now())
                    if quarantined: report.quality_flags["price_bars"] = (f"quarantined:{quarantined}",)
                if indianapi_permitted:
                    for symbol in canonical:
                        try:
                            if "fundamentals" in required or "ownership" in required:
                                calls, _accepted, observed = self._refresh_company(
                                    symbol,
                                    include_stats=not core_fundamentals_only,
                                    include_series=(
                                        "fundamentals" in required and not core_fundamentals_only
                                    ),
                                )
                                report.provider_calls += calls; warnings.extend(observed)
                                if "fundamentals" in required and not core_fundamentals_only:
                                    calls, _accepted, observed = self._refresh_analyst(symbol)
                                    report.provider_calls += calls; warnings.extend(observed)
                            if "company_evidence" in required:
                                calls, _accepted, observed = self._refresh_evidence(symbol)
                                report.provider_calls += calls; warnings.extend(observed)
                            if "transcripts" in required:
                                calls, _accepted, observed = self._refresh_evidence(symbol, transcripts_only=True)
                                report.provider_calls += calls; warnings.extend(observed)
                        except BudgetExhaustedError as exc:
                            budget_exhausted_reason = str(exc)
                            break
                if "regime_indices" in required and not budget_exhausted_reason:
                    if indianapi_permitted and not self._fresh("indices", "*"):
                        try:
                            response = self._request("indices", scope="*")
                        except ProviderError as exc:
                            report.provider_calls += 1
                            calls_by_requirement["regime_indices"] += 1
                            warnings.append(
                                f"indianapi indices snapshot unavailable; continuing with official NSE history: "
                                f"{type(exc).__name__}: {exc}"
                            )
                        else:
                            report.provider_calls += 1
                            calls_by_requirement["regime_indices"] += 1
                            parsed = parse_indices(
                                response.payload,
                                fetched_at=response.fetched_at,
                                raw_payload_id=response.raw_payload_id,
                            )
                            self.market.upsert_indices(parsed.records)
                            warnings.extend(parsed.warnings)
                    calls, _accepted, observed = self._refresh_nse_index_history(boundary)
                    report.provider_calls += calls; warnings.extend(observed)
                    calls_by_requirement["regime_indices"] += calls
                if "regime_macro" in required and not budget_exhausted_reason:
                    calls, _accepted, observed = self._refresh_rbi_macro()
                    report.provider_calls += calls; warnings.extend(observed)
                    calls_by_requirement["regime_macro"] += calls
                if "market_movers" in required and indianapi_permitted and not budget_exhausted_reason:
                    for endpoint_key in ("trending", "most_active", "price_shockers", "week_52"):
                        if self._fresh(endpoint_key, "*"):
                            continue
                        response = self._request(endpoint_key, scope="*"); report.provider_calls += 1
                        calls_by_requirement["market_movers"] += 1
                        parsed = parse_movers(response.payload, list_kind=endpoint_key, fetched_at=response.fetched_at,
                                              raw_payload_id=response.raw_payload_id)
                        self.market.upsert_movers(parsed.records); warnings.extend(parsed.warnings)
                if "screener_quotes" in required and indianapi_permitted:
                    self.screener.materialize(snapshot_at=utc_now(), stale_after_seconds=self.settings.screener_refresh_seconds * 2)

            read_boundary = utc_now() if permitted else boundary
            for requirement in required:
                if requirement in {"regime_indices", "regime_macro", "market_movers"}:
                    status = self._cached_market_status(requirement, read_boundary)
                    status = replace(
                        status,
                        provider_calls=calls_by_requirement.get(requirement, 0) if permitted else 0,
                    )
                    report.statuses[requirement] = status
                    if status.status == "loaded" and not permitted: report.cache_hits += 1
                    continue
                for symbol in canonical:
                    key = f"{requirement}:{symbol}"
                    status = self._cached_status(requirement, symbol, read_boundary, horizon)
                    report.statuses[key] = status
                    if status.status == "loaded" and status.provider_calls == 0: report.cache_hits += 1
            if warnings:
                report.quality_flags["parser_warnings"] = tuple(dict.fromkeys(warnings))[:50]
            if budget_exhausted_reason:
                report.quality_flags["budget"] = (budget_exhausted_reason,)
                report.skipped_reason = (
                    f"budget exhausted after {report.provider_calls} completed provider calls; "
                    "completed records and watermarks were preserved"
                )
            if report.run_id:
                final_status = (
                    "stale" if budget_exhausted_reason
                    else "loaded" if all(item.ok for item in report.statuses.values())
                    else "error"
                )
                self.operations.finish_run(
                    report.run_id, status=final_status, provider_calls=report.provider_calls,
                    summary=report.as_dict(),
                )
        except Exception as exc:
            report.quality_flags["coordinator"] = (f"{type(exc).__name__}: {exc}",)
            if report.run_id:
                self.operations.finish_run(
                    report.run_id, status="error", provider_calls=report.provider_calls,
                    summary=report.as_dict(),
                )
            raise
        finally:
            if permitted:
                self.leases.release(LEASE_NAME, holder)
        return report


__all__ = ["IndiaIngestionCoordinator", "LEASE_NAME", "LEASE_TTL"]
