"""Gather the evidence a run scores from, before the graph starts.

Everything here is *input acquisition*, and all of it obeys the same two rules.

**Cache-first.** No loader refreshes unless the caller explicitly asked and the
decision date is today. A historical run reads stored evidence only, so a
reproduction cannot be contaminated by current prices or current filings.

**Fail-closed.** A source that is missing produces a status string, not a
fabricated value and not an exception. India in particular never substitutes US
rates when an RBI/DBIE export is unavailable — its rate and macro-growth
regimes stay UNKNOWN, which is the honest answer.

Provider precedence for fundamentals is deterministic: the canonical India
store, then yfinance, then FMP Stable, then an authorised operator-imported
Screener file. The fetcher-level import is disabled so the live provider gets
first chance to fill a primary-provider gap.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from investment_research.contracts.fundamentals import FundamentalSnapshot
from investment_research.contracts.market import (
    normalize_market,
    normalize_ticker_for_market,
)
from investment_research.data.acquisition.us.fmp import (
    FMPStableClient,
    FMPYFinanceClientAdapter,
    fmp_fallback_needed,
    merge_fundamental_snapshots,
)
from investment_research.data.acquisition.us.market_data import MarketDataService, RegimeMarketData
from investment_research.data.imports.store import (
    DEFAULT_SCREENER_IMPORT_DB_PATH,
    ScreenerImportStore,
    merge_snapshot_with_import,
)
from investment_research.data.ingestion.coverage import IndiaCoverageReport
from investment_research.data.snapshots.fetcher import FundamentalIngestionService
from investment_research.data.snapshots.store import SnapshotStore
from investment_research.pipeline.assembly.diagnostics import compact_error
from investment_research.platform.settings.runtime import DEFAULT_DB_PATH
from investment_research.platform.time import known_by_datetime


def prepare_india_coverage(
    tickers: list[str],
    *,
    as_of_date: str,
    horizon: str,
    refresh: bool,
    include_macro: bool = True,
    coordinator: Any | None = None,
) -> IndiaCoverageReport:
    """Run the India preflight before any graph input loader."""

    settings = getattr(coordinator, "settings", None)
    if coordinator is None:
        from investment_research.platform.settings.india_provider import load_india_data_settings
        from investment_research.data.ingestion.india_coordinator import IndiaIngestionCoordinator
        from investment_research.data.ingestion.india_pipeline import ensure_database_schema
        from investment_research.data.acquisition.india.indianapi_client import IndianApiClient
        from investment_research.data.store.engine import get_engine
        from investment_research.data.store.repositories.lineage import RawPayloadRepository

        engine = get_engine()
        ensure_database_schema(engine)
        settings = load_india_data_settings()
        client = (
            IndianApiClient(settings, raw_payload_repository=RawPayloadRepository(engine))
            if refresh and settings.indian_api_available and str(as_of_date)[:10] == date.today().isoformat()
            else None
        )
        coordinator = IndiaIngestionCoordinator(engine=engine, client=client, settings=settings)
    requirements = {
        "daily_bars", "fundamentals", "ownership", "company_evidence",
        "transcripts", "regime_indices",
    }
    if include_macro:
        requirements.add("regime_macro")
    report = coordinator.ensure_coverage(
        tickers,
        known_by_datetime(as_of_date),
        horizon,
        requirements,
        refresh,
    )
    circuit = getattr(getattr(coordinator, "client", None), "circuit_diagnostics", None)
    if isinstance(circuit, dict):
        report.supplementary_sources["indianapi_circuit"] = dict(circuit)
    if settings is not None and settings.supplementary_exa_enabled:
        if refresh:
            try:
                from investment_research.data.ingestion.india_web_evidence import (
                    IndiaWebEvidenceIngestor,
                )

                statuses = IndiaWebEvidenceIngestor(
                    repository=coordinator.evidence,
                ).refresh(
                    tickers,
                    as_of=known_by_datetime(as_of_date),
                    lookback_days=settings.supplementary_exa_lookback_days,
                )
                report.supplementary_sources["exa"] = {
                    "status": "completed",
                    "tickers": {
                        ticker: status.as_dict() for ticker, status in sorted(statuses.items())
                    },
                }
            except Exception as exc:
                report.supplementary_sources["exa"] = {
                    "status": "error",
                    "reason": compact_error(exc),
                }
        else:
            report.supplementary_sources["exa"] = {
                "status": "cache_only",
                "reason": "historical or refresh-disabled run; normalized stored evidence is reused",
            }
    else:
        report.supplementary_sources["exa"] = {
            "status": "disabled",
            "reason": "INVESTMENT_RESEARCH_ENABLE_EXA is not enabled",
        }
    return report


def _latest_snapshot(
    store: SnapshotStore,
    ticker: str,
    *,
    known_by: str | None = None,
) -> FundamentalSnapshot | None:
    return store.load_latest_snapshot(ticker, known_by=known_by)


def load_fundamental_snapshots(
    tickers: list[str],
    *,
    market: str = "US",
    db_path: str | Path = DEFAULT_DB_PATH,
    refresh_data: bool = True,
    allow_cache_fallback: bool = True,
    screener_import_db_path: str | Path = DEFAULT_SCREENER_IMPORT_DB_PATH,
    as_of_date: str | None = None,
) -> tuple[list[FundamentalSnapshot], dict[str, str], dict[str, list[str]]]:
    """Fetch live fundamentals when requested, falling back to cached snapshots."""

    store = SnapshotStore(str(db_path))
    repository_snapshots: dict[str, FundamentalSnapshot] = {}
    if str(market).strip().upper() == "INDIA":
        try:
            from investment_research.data.projection.india.india_fundamental import IndiaFundamentalAdapter

            known_by = known_by_datetime(as_of_date)
            use_current_symbol_metadata = (
                str(as_of_date or date.today().isoformat())[:10] == date.today().isoformat()
            )
            repository_snapshots = {
                item.ticker: item
                for item in IndiaFundamentalAdapter(
                    allow_current_symbol_metadata=use_current_symbol_metadata
                ).snapshots(tickers, known_by=known_by)
            }
        except Exception:
            repository_snapshots = {}
    screener_store = None
    if str(market).strip().upper() == "INDIA" and Path(screener_import_db_path).exists():
        screener_store = ScreenerImportStore(screener_import_db_path)
    # Provider precedence is deterministic: yfinance -> FMP Stable -> an
    # authorized operator-imported Screener file.  The fetcher-level import is
    # disabled here so the live provider gets the first opportunity to fill a
    # primary-provider gap.
    ingestion = FundamentalIngestionService(
        store=store,
        screener_store=screener_store,
        enable_screener_fallback=False,
    )
    fmp_client = FMPStableClient.from_environment() if refresh_data else None
    fmp_ingestion = (
        FundamentalIngestionService(
            store=store,
            client=FMPYFinanceClientAdapter(fmp_client, market),
            enable_screener_fallback=False,
        )
        if fmp_client is not None
        else None
    )
    snapshots: list[FundamentalSnapshot] = []
    status: dict[str, str] = {}
    errors: dict[str, list[str]] = {}

    for ticker in tickers:
        snapshot: FundamentalSnapshot | None = repository_snapshots.get(ticker)
        repository_loaded = snapshot is not None
        fetch_error: str | None = None
        if repository_loaded:
            status[ticker] = f"india_store:{snapshot.as_of_date}"

        if refresh_data and snapshot is None:
            try:
                snapshot = ingestion.fetch_snapshot(
                    ticker,
                    market=market,
                    as_of_date=as_of_date,
                    persist=False,
                )
                status[ticker] = f"fetched:{snapshot.as_of_date}"
            except Exception as exc:
                fetch_error = compact_error(exc)
                status[ticker] = f"fetch_error:{fetch_error}"

        if (
            refresh_data
            and fmp_ingestion is not None
            and not repository_loaded
            and (snapshot is None or fmp_fallback_needed(snapshot))
        ):
            try:
                fmp_snapshot = fmp_ingestion.fetch_snapshot(
                    ticker,
                    market=market,
                    as_of_date=as_of_date,
                    persist=False,
                )
                if snapshot is None:
                    snapshot = fmp_snapshot
                    status[ticker] = f"fmp_primary:{snapshot.as_of_date}"
                else:
                    snapshot, fmp_fields = merge_fundamental_snapshots(
                        snapshot,
                        fmp_snapshot,
                    )
                    if fmp_fields:
                        status[ticker] = (
                            f"{status.get(ticker, 'fetched')}|"
                            f"fmp_fallback:{len(fmp_fields)}"
                        )
                    else:
                        status[ticker] = (
                            f"{status.get(ticker, 'fetched')}|fmp_no_additional_fields"
                        )
            except Exception as exc:
                fmp_error = compact_error(exc)
                status[ticker] = (
                    f"{status.get(ticker, 'fetch_error')}|fmp_error:{fmp_error}"
                )

        if snapshot is None and (allow_cache_fallback or not refresh_data):
            cached = _latest_snapshot(store, ticker, known_by=as_of_date)
            if cached is not None:
                snapshot = cached
                cache_status = f"cache:{cached.as_of_date}"
                status[ticker] = f"{status[ticker]}|{cache_status}" if ticker in status else cache_status

        if (
            snapshot is not None
            and screener_store is not None
            and "screener_import" not in snapshot.source_freshness
        ):
            snapshot, _ = merge_snapshot_with_import(
                snapshot,
                screener_store,
                known_by=snapshot.as_of_date,
            )

        if snapshot is not None:
            import_status = snapshot.source_freshness.get("screener_import")
            if isinstance(import_status, dict):
                fallback_count = len(import_status.get("fallback_fields") or [])
                diagnostic_count = len(import_status.get("diagnostics") or [])
                if fallback_count:
                    status[ticker] = f"{status.get(ticker, 'loaded')}|screener_import_fallback:{fallback_count}"
                elif diagnostic_count:
                    status[ticker] = f"{status.get(ticker, 'loaded')}|screener_import_diagnostics:{diagnostic_count}"
            if refresh_data:
                store.save_snapshot(snapshot)

        if snapshot is None:
            message = "No usable fundamental snapshot."
            if fetch_error:
                message = f"{message} Live fetch failed: {fetch_error}"
            errors.setdefault(ticker, []).append(message)
            status.setdefault(ticker, "missing")
            continue

        snapshots.append(snapshot)

    return snapshots, status, errors


def _market_data_usable(
    market_data: RegimeMarketData,
    *,
    require_macro: bool,
) -> bool:
    if market_data.price_frame.empty or market_data.vix_frame.empty:
        return False
    if require_macro and (market_data.macro_frame is None or market_data.macro_frame.empty):
        return False
    return True


def load_regime_market_data(
    *,
    market: str = "US",
    as_of_date: str | None = None,
    include_macro: bool = True,
    refresh_data: bool = True,
    allow_cache_fallback: bool = True,
    benchmark_symbol: str | None = None,
    vix_symbol: str | None = None,
) -> RegimeMarketData:
    """Load market-native regime inputs with live-first/cache fallback behavior.

    India deliberately never substitutes US rates when an RBI/DBIE export is
    unavailable. Its rate and macro-growth regimes remain UNKNOWN instead.
    """

    normalized_market = normalize_market(market)
    if normalized_market == "INDIA":
        try:
            from investment_research.data.projection.india.india_regime import IndiaRegimeAdapter

            stored = IndiaRegimeAdapter().load(
                known_by=known_by_datetime(as_of_date),
                include_macro=include_macro,
            )
            if stored is not None and _market_data_usable(stored, require_macro=False):
                return stored
            return RegimeMarketData(
                price_frame=pd.DataFrame(),
                vix_frame=pd.DataFrame(),
                macro_frame=None,
                source_status={
                    "benchmark": "missing:india_store",
                    "volatility": "missing:india_store",
                    "macro": "missing:rbi_dbie" if include_macro else "disabled:caller",
                },
            )
        except Exception as exc:
            reason = compact_error(exc)
            return RegimeMarketData(
                price_frame=pd.DataFrame(),
                vix_frame=pd.DataFrame(),
                macro_frame=None,
                source_status={
                    "benchmark": f"error:india_store:{reason}",
                    "volatility": f"error:india_store:{reason}",
                    "macro": f"error:india_store:{reason}" if include_macro else "disabled:caller",
                },
            )

    # For latest runs, let MarketDataService use its default end-date convention.
    service_as_of = None if as_of_date in (None, "", date.today().isoformat()) else as_of_date
    require_macro = bool(include_macro and normalized_market == "US")

    if refresh_data:
        fresh_service = MarketDataService(price_ttl_days=0, fred_ttl_days=0)
        fresh = fresh_service.get_regime_inputs(
            as_of_date=service_as_of,
            market=normalized_market,
            benchmark_symbol=benchmark_symbol,
            vix_symbol=vix_symbol,
            include_macro=include_macro,
        )
        if _market_data_usable(fresh, require_macro=require_macro) or not allow_cache_fallback:
            return fresh

    cache_service = MarketDataService(price_ttl_days=3650, fred_ttl_days=3650)
    return cache_service.get_regime_inputs(
        as_of_date=service_as_of,
        market=normalized_market,
        benchmark_symbol=benchmark_symbol,
        vix_symbol=vix_symbol,
        include_macro=include_macro,
    )

