from __future__ import annotations

import tempfile
import unittest
import sqlite3
import pandas as pd
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import func, select

from investment_research.platform.settings.india_provider import IndiaDataSettings
from investment_research.platform.settings.storage import StorageSettings, sqlite_database_url
from investment_research.data.projection.india import (
    IndiaFundamentalAdapter,
    IndiaOwnershipAdapter,
    IndiaPriceHistoryAdapter,
    IndiaRegimeAdapter,
    IndiaStoredEvidenceFeeder,
    PartialAdjustedPriceHistoryError,
)
from investment_research.contracts.coverage import BudgetExhaustedError, ProviderError
from investment_research.data.acquisition.india.indianapi_client import IndianApiClient
from investment_research.data.ingestion.india_coordinator import IndiaIngestionCoordinator
from investment_research.data.ingestion.india_acceptance import run_live_acceptance
from investment_research.data.ingestion.scheduler import (
    backup_sqlite,
    enforce_raw_retention,
    repair_sec_only_price_quality,
    restore_sqlite,
)
from investment_research.data.ingestion.gap_fill import fill_isolated_gaps, missing_official_sessions
from investment_research.data.acquisition.india.parsers.normalized import (
    parse_company,
    parse_evidence,
    parse_historical_series,
    parse_historical_stats,
    parse_live_quotes,
    parse_analyst,
    parse_statement,
)
from investment_research.data.store.engine import build_engine, create_schema, session_scope
from investment_research.data.store.models import (
    AnalystSnapshot,
    CorporateAction,
    HistoricalSeriesPoint,
    RawPayload,
)
from investment_research.data.store.records import (
    AnalystRecord,
    EvidenceRecord,
    IndexLevelRecord,
    PriceBarRecord,
    SymbolRecord,
)
from investment_research.data.store.repositories import (
    CompanyRepository,
    EvidenceRepository,
    MarketRepository,
    PriceRepository,
    QuoteRepository,
    RawPayloadRepository,
    ScreenerRepository,
    SymbolRepository,
)
from investment_research.contracts.evidence import ContentType, IngestionRequest


class _Response:
    status_code = 200
    headers = {"content-type": "application/json", "x-api-key": "must-not-persist"}

    def json(self):
        return {"ok": True}


class NormalizedIngestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        settings = StorageSettings(
            database_url=sqlite_database_url(root / "india.sqlite"),
            sqlite_path=root / "india.sqlite",
            raw_payload_root=root / "raw",
        )
        self.engine = build_engine(settings)
        self.storage = settings
        create_schema(self.engine)
        SymbolRepository(self.engine).upsert([
            SymbolRecord(symbol="RELIANCE", nse_symbol="RELIANCE", company_name="Reliance Industries", sector="Energy")
        ])
        self.now = datetime(2026, 8, 11, 10, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.engine.dispose()
        self.temporary.cleanup()

    def test_quote_parser_keeps_previous_close_separate_from_ltp(self) -> None:
        parsed = parse_live_quotes({"data": [{
            "symbol": "RELIANCE", "open": "1400", "high": "1425", "low": "1390",
            "close": "1395", "ltp": "1420", "volume": "1,200,000",
            "timestamp": "2026-08-11T09:59:00Z",
        }]}, fetched_at=self.now)
        quote = parsed.records[0]
        self.assertEqual(quote.provider_close, 1395.0)
        self.assertEqual(quote.ltp, 1420.0)
        QuoteRepository(self.engine).upsert(parsed.records)
        latest = QuoteRepository(self.engine).latest_quotes(["RELIANCE.NS"], known_by=self.now)
        self.assertEqual(latest[0].ltp, 1420.0)

    def test_price_history_is_normalized_only_as_historical_series(self) -> None:
        payload = {"datasets": [{"metric": "Price", "values": [["2026-08-07", "1334.80"]]}]}
        parsed = parse_historical_series(payload, symbol="RELIANCE", fetched_at=self.now)
        self.assertEqual(len(parsed.records), 1)
        CompanyRepository(self.engine).upsert_series(parsed.records)
        with session_scope(self.engine) as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(HistoricalSeriesPoint)), 1)

    def test_statement_parser_accepts_metric_by_period_shape(self) -> None:
        parsed = parse_statement({"data": {"income_statement": {"annual": {
            "Revenue": {"Mar 2025": "1,000", "Mar 2026": "1,200"},
            "Net Income": {"Mar 2025": "80", "Mar 2026": "95"},
        }}}}, symbol="RELIANCE", statement="income", period_type="annual", fetched_at=self.now)
        self.assertEqual(len(parsed.records), 2)
        self.assertEqual(parsed.records[-1].line_items["Revenue"], 1200.0)

    def test_company_and_historical_stats_are_pit_queryable(self) -> None:
        stock = {
            "companyName": "Reliance Industries", "industry": "Oil & Gas",
            "companyProfile": {"mgIndustry": "Oil & Gas"},
            "stockDetailsReusableData": {"marketCap": "1950000", "pPerEBasicExcludingExtraordinaryItemsTTM": "24.5"},
            "financials": [{
                "EndDate": "2026-03-31", "Type": "Annual", "FiscalYear": "2026",
                "stockFinancialMap": {"INC": [{"key": "NetIncome", "value": "81000"}]},
            }],
            "recentNews": [{"id": 1, "headline": "Refinery update", "summary": "A sufficiently detailed company update for stored evidence.",
                            "date": "2026-08-10T10:00:00Z", "url": "/markets/reliance-update.html"}],
        }
        bundle = parse_company(stock, symbol="RELIANCE", fetched_at=self.now)
        repo = CompanyRepository(self.engine)
        repo.upsert_snapshots(bundle.snapshots)
        repo.upsert_financial_periods(bundle.financial_periods)
        EvidenceRepository(self.engine).upsert(bundle.evidence)

        self.assertIsNone(repo.latest_snapshot("RELIANCE", known_by=self.now - timedelta(seconds=1)))
        snapshot = repo.latest_snapshot("RELIANCE.NS", known_by=self.now + timedelta(seconds=1))
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.market_cap, 1_950_000.0)
        self.assertEqual(len(repo.financials("RELIANCE", known_by=self.now + timedelta(seconds=1))), 1)

        stats = parse_historical_stats({"data": {
            "shareholding_pattern_quarterly": {"Promoters": {"Jun 2026": 50.1}, "FIIs": {"Jun 2026": 20.2}},
            "ratios": {"ROE %": {"Mar 2026": 18.0}},
        }}, symbol="RELIANCE", fetched_at=self.now)
        repo.upsert_shareholding(stats.shareholding)
        self.assertEqual(len(repo.shareholding("RELIANCE", known_by=self.now + timedelta(seconds=1))), 2)

    def test_analyst_age_snapshots_have_distinct_dates_and_idempotent_natural_keys(self) -> None:
        parsed = parse_analyst({
            "priceTargetSnapshots": {
                "PriceTargetSnapshot": [
                    {"Age": "OneWeekAgo", "Mean": 1500, "CurrencyCode": "INR"},
                    {"Age": "ThirtyDaysAgo", "Mean": 1450, "CurrencyCode": "INR"},
                    {"Age": "SixtyDaysAgo", "Mean": 1400, "CurrencyCode": "INR"},
                    {"Age": "NinetyDaysAgo", "Mean": 1350, "CurrencyCode": "INR"},
                ]
            }
        }, symbol="RELIANCE", measure="target_price", fetched_at=self.now)

        self.assertEqual(
            [item.snapshot_date.isoformat() for item in parsed.records],
            ["2026-08-04", "2026-07-12", "2026-06-12", "2026-05-13"],
        )
        repository = CompanyRepository(self.engine)
        self.assertEqual(repository.upsert_analyst(parsed.records), 4)
        self.assertEqual(repository.upsert_analyst(parsed.records), 0)

        revised = AnalystRecord(**{
            **parsed.records[0].__dict__,
            "id": "changed-provider-shape-id",
            "value": 1510,
            "fetched_at": self.now + timedelta(minutes=1),
            "available_at": self.now + timedelta(minutes=1),
        })
        self.assertEqual(repository.upsert_analyst([revised]), 1)
        with session_scope(self.engine) as session:
            rows = list(session.scalars(select(AnalystSnapshot)))
            self.assertEqual(len(rows), 4)
            latest = next(row for row in rows if row.snapshot_date == revised.snapshot_date)
            self.assertEqual(latest.value, 1510)

    def test_empty_analyst_age_snapshots_are_skipped(self) -> None:
        parsed = parse_analyst({
            "priceTargetSnapshots": {
                "PriceTargetSnapshot": [
                    {"Age": "OneWeekAgo", "Mean": None, "NumberOfEstimates": None},
                    {"Age": "ThirtyDaysAgo", "Mean": None, "NumberOfEstimates": None},
                ]
            }
        }, symbol="ATGL", measure="target_price", fetched_at=self.now)

        self.assertEqual(parsed.records, ())
        self.assertEqual(parsed.skipped, 2)
        self.assertEqual(parsed.warnings, ("target_price: no usable analyst values",))

    def test_transcript_and_news_signal_reads_obey_known_by(self) -> None:
        news = parse_evidence([{"id": "n1", "title": "Results", "summary": "Detailed result commentary " * 10,
                                "date": "2026-08-10", "url": "https://example.test/n1"}],
                              symbol="RELIANCE", kind="news", fetched_at=self.now)
        transcript = parse_evidence([{"id": "t1", "title": "Q1 call", "text": "Management discussion " * 10,
                                      "date": "2026-08-09", "url": "https://example.test/t1"}],
                                    symbol="RELIANCE", kind="transcript", fetched_at=self.now)
        repository = EvidenceRepository(self.engine)
        repository.upsert([*news.records, *transcript.records])
        self.assertEqual(repository.signals(
            "RELIANCE", self.now - timedelta(days=7), self.now, known_by=self.now - timedelta(seconds=1)
        ), [])
        self.assertEqual(len(repository.signals(
            "RELIANCE", self.now - timedelta(days=7), self.now, known_by=self.now + timedelta(seconds=1)
        )), 2)

    def test_nested_corporate_action_payload_normalizes_dates_and_values(self) -> None:
        parsed = parse_evidence({"data": {"dividends": [{
            "id": "d1", "purpose": "Interim dividend", "actionType": "dividend",
            "announcementDate": "2026-08-01", "exDate": "2026-08-14",
            "recordDate": "2026-08-15", "amount": "5.50",
        }]}}, symbol="RELIANCE", kind="corporate_action", fetched_at=self.now)
        self.assertEqual(len(parsed.records), 1)
        EvidenceRepository(self.engine).upsert(parsed.records)
        with session_scope(self.engine) as session:
            row = session.get(CorporateAction, parsed.records[0].id)
            self.assertEqual(row.ex_date.isoformat(), "2026-08-14")
            self.assertEqual(row.record_date.isoformat(), "2026-08-15")
            self.assertEqual(row.value, 5.5)

    def test_corporate_action_upsert_resolves_natural_key_when_content_id_changes(self) -> None:
        first = parse_evidence([{
            "id": "provider-shape-a", "actionType": "dividend", "exDate": "2026-08-14",
            "recordDate": "2026-08-15", "purpose": "Interim dividend",
        }], symbol="RELIANCE", kind="corporate_action", fetched_at=self.now).records[0]
        second = EvidenceRecord(
            **{
                **first.__dict__,
                "id": "different-content-id",
                "title": "Interim dividend — corrected display title",
                "fetched_at": self.now + timedelta(minutes=1),
                "available_at": self.now + timedelta(minutes=1),
            }
        )
        repository = EvidenceRepository(self.engine)

        self.assertEqual(repository.upsert([first]), 1)
        self.assertEqual(repository.upsert([second]), 1)

        with session_scope(self.engine) as session:
            rows = list(session.scalars(select(CorporateAction)))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].id, first.id)
            self.assertEqual(rows[0].title, second.title)

    def test_same_day_final_and_special_dividends_remain_distinct(self) -> None:
        bundle = parse_company({
            "stockCorporateActionData": {
                "dividend": [
                    {
                        "tickerId": "S0003226",
                        "xdDate": "2026-07-24",
                        "remarks": "Rs.525 per share Final Dividend",
                        "value": 525,
                    },
                    {
                        "tickerId": "S0003226",
                        "xdDate": "2026-07-24",
                        "remarks": "Rs.131 per share Special Dividend",
                        "value": 131,
                    },
                ]
            }
        }, symbol="RELIANCE", fetched_at=self.now)

        actions = [item for item in bundle.evidence if item.kind == "corporate_action"]
        self.assertEqual(len(actions), 2)
        self.assertEqual(len({item.source_record_id for item in actions}), 2)
        repository = EvidenceRepository(self.engine)
        self.assertEqual(repository.upsert(actions), 2)
        self.assertEqual(repository.upsert(actions), 0)
        with session_scope(self.engine) as session:
            rows = list(session.scalars(select(CorporateAction)))
            self.assertEqual(len(rows), 2)
            self.assertEqual({row.value for row in rows}, {525.0, 131.0})

    def test_raw_payload_file_has_queryable_database_lineage(self) -> None:
        settings = IndiaDataSettings(
            indian_api_enabled=True, indian_api_base_url="https://dev.indianapi.in",
            indian_api_key="test-key", daily_request_budget=0, timeout_seconds=1.0,
        )
        client = IndianApiClient(
            settings, storage=self.storage, transport=lambda *_args, **_kwargs: _Response(),
            raw_payload_repository=RawPayloadRepository(self.engine),
        )
        response = client.request("ping")
        self.assertIsNotNone(response.raw_payload_id)
        with session_scope(self.engine) as session:
            row = session.get(RawPayload, response.raw_payload_id)
            self.assertIsNotNone(row)
            self.assertNotIn("test-key", str(row.response_headers))
            self.assertIn("REDACTED", str(row.response_headers))

    def test_bounded_acceptance_report_measures_usage_without_key_material(self) -> None:
        class Client:
            usage_calls = 0

            def usage(inner_self):
                inner_self.usage_calls += 1
                total = 10 if inner_self.usage_calls == 1 else 13
                return SimpleNamespace(payload={"total_requests": total})

            def request(inner_self, endpoint, **_kwargs):
                payload = (
                    {"data": [{"symbol": "RELIANCE", "close": 1400, "ltp": 1410}]}
                    if endpoint == "nse_stock_batch_live_price"
                    else {"companyName": "Reliance Industries"}
                )
                return SimpleNamespace(
                    payload=payload, fetched_at=self.now, raw_payload_id=f"raw-{endpoint}", status_code=200,
                )

        report = run_live_acceptance(
            client=Client(), engine=self.engine, batch_symbols=["RELIANCE"],
            evidence_symbol="RELIANCE", endpoint_keys=("company",),
        )
        self.assertEqual(report["usage_delta"], 3)
        self.assertEqual(report["results"]["quotes"]["parsed_symbols"], 1)
        self.assertFalse(report["key_material_included"])

    def test_cached_screener_materializes_freshness_and_fundamentals(self) -> None:
        PriceRepository(self.engine).upsert_bars([PriceBarRecord(
            symbol="RELIANCE", interval="1d", bar_at=self.now - timedelta(days=1),
            open=1390, high=1430, low=1380, close=1420, previous_close=1400, volume=1_000_000,
            source="nse_udiff_bhavcopy", available_at=self.now - timedelta(hours=12),
        )])
        QuoteRepository(self.engine).upsert(parse_live_quotes({"data": [{
            "symbol": "RELIANCE", "ltp": 1425, "close": 1420, "volume": 1_500_000,
            "timestamp": self.now.isoformat(),
        }]}, fetched_at=self.now).records)
        CompanyRepository(self.engine).upsert_snapshots(parse_company({
            "stockDetailsReusableData": {"marketCap": "1950000", "pPerEBasicExcludingExtraordinaryItemsTTM": "24.5"}
        }, symbol="RELIANCE", fetched_at=self.now).snapshots)
        EvidenceRepository(self.engine).upsert(parse_evidence([{
            "id": "dividend-1", "actionType": "dividend", "exDate": "2026-08-15",
            "announcementDate": "2026-08-10", "purpose": "Interim dividend",
        }], symbol="RELIANCE", kind="corporate_action", fetched_at=self.now).records)
        repository = ScreenerRepository(self.engine)
        self.assertEqual(repository.materialize(snapshot_at=self.now + timedelta(seconds=1)), 1)
        result = repository.query(filters={"sector": "Energy", "min_market_cap": 1_000_000}, known_by=self.now + timedelta(seconds=2))
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["items"][0]["price"], 1425.0)
        self.assertEqual(result["items"][0]["market_cap"], 1_950_000.0)
        self.assertIn("price_age_seconds", result["items"][0]["freshness"])
        event_result = repository.query(
            filters={"event": "action:dividend"}, known_by=self.now + timedelta(seconds=2),
        )
        self.assertEqual(event_result["count"], 1)
        stale_result = repository.query(known_by=self.now + timedelta(minutes=10))
        self.assertTrue(stale_result["items"][0]["stale"])

    def test_price_history_adapter_is_pit_safe_and_preserves_repository_lineage(self) -> None:
        repository = PriceRepository(self.engine)
        repository.upsert_bars([
            PriceBarRecord(
                symbol="RELIANCE", interval="1d", bar_at=self.now - timedelta(days=2),
                open=100, high=106, low=99, close=104, adjusted_close=102,
                volume=1_000, delivery_quantity=600, delivery_percent=60,
                source="nse_udiff_bhavcopy", available_at=self.now - timedelta(hours=1),
            ),
            PriceBarRecord(
                symbol="RELIANCE", interval="1d", bar_at=self.now - timedelta(days=1),
                open=104, high=109, low=103, close=108, adjusted_close=106,
                volume=1_100, delivery_quantity=650, delivery_percent=59,
                source="nse_udiff_bhavcopy", available_at=self.now + timedelta(hours=1),
            ),
        ])

        frame = IndiaPriceHistoryAdapter(repository).history(
            "RELIANCE.NS",
            self.now - timedelta(days=3),
            self.now + timedelta(days=1),
            known_by=self.now,
        )

        self.assertEqual(len(frame), 1)
        self.assertEqual(frame.iloc[0]["Close"], 104)
        self.assertEqual(frame.iloc[0]["Delivery Quantity"], 600)
        self.assertEqual(frame.attrs["price_source"], "india_price_repository:nse_udiff_bhavcopy")
        self.assertEqual(frame.attrs["adjustment_coverage"], "complete")
        self.assertIsNone(frame.index.tz)

    def test_price_history_adapter_rejects_partial_adjusted_close_coverage(self) -> None:
        repository = PriceRepository(self.engine)
        repository.upsert_bars([
            PriceBarRecord(
                symbol="RELIANCE", interval="1d", bar_at=self.now - timedelta(days=2),
                open=100, high=106, low=99, close=104, adjusted_close=102,
                source="nse_udiff_bhavcopy", available_at=self.now - timedelta(hours=2),
            ),
            PriceBarRecord(
                symbol="RELIANCE", interval="1d", bar_at=self.now - timedelta(days=1),
                open=104, high=109, low=103, close=108,
                source="nse_udiff_bhavcopy", available_at=self.now - timedelta(hours=1),
            ),
        ])

        with self.assertRaises(PartialAdjustedPriceHistoryError):
            IndiaPriceHistoryAdapter(repository).history(
                "RELIANCE.NS",
                self.now - timedelta(days=3),
                self.now,
                known_by=self.now,
            )

    def test_coordinator_live_refresh_then_warm_cache_makes_zero_calls(self) -> None:
        calls: list[dict] = []

        def transport(_method, _url, **kwargs):
            calls.append(kwargs)
            response = _Response()
            response.json = lambda: {"data": [{
                "symbol": "RELIANCE", "ltp": 1425, "close": 1420,
                "open": 1400, "high": 1430, "low": 1390,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }]}
            return response

        settings = IndiaDataSettings(
            indian_api_enabled=True, indian_api_base_url="https://dev.indianapi.in",
            indian_api_key="test-key", batch_size=50, daily_request_budget=0,
            screener_refresh_seconds=120, timeout_seconds=1.0, raw_payload_ttl_days=180,
        )
        client = IndianApiClient(settings, storage=self.storage, transport=transport)
        coordinator = IndiaIngestionCoordinator(engine=self.engine, client=client, settings=settings)
        live = coordinator.ensure_coverage(
            ["RELIANCE.NS"], datetime.now(timezone.utc), "long_term", {"screener_quotes"}, True,
        )
        self.assertEqual(live.provider_calls, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(live.statuses["screener_quotes:RELIANCE"].status, "loaded")

        warm = coordinator.ensure_coverage(
            ["RELIANCE.NS"], datetime.now(timezone.utc), "long_term", {"screener_quotes"}, False,
        )
        self.assertEqual(warm.provider_calls, 0)
        self.assertEqual(warm.cache_hits, 1)
        self.assertEqual(len(calls), 1)

    def test_optional_company_endpoint_422_preserves_company_data_and_continues_universe(self) -> None:
        now = datetime.now(timezone.utc)
        calls: list[tuple[str, str]] = []

        class Client:
            available = True
            raw_payload_repository = None

            def request(self, endpoint, **kwargs):
                params = kwargs.get("params") or {}
                symbol = str(params.get("name") or params.get("stock_name") or "")
                calls.append((endpoint, symbol))
                if endpoint in {"historical_stats", "historical_data"}:
                    raise ProviderError(f"HTTP 422 from {endpoint}")
                if endpoint == "stock":
                    payload = {
                        "companyName": f"{symbol} Limited",
                        "companyProfile": {"mgSector": "Utilities"},
                        "stockDetailsReusableData": {"marketCap": "100000"},
                        "financials": [
                            {
                                "EndDate": f"{year}-03-31",
                                "Type": "Annual",
                                "FiscalYear": str(year),
                                "stockFinancialMap": {
                                    "INC": [
                                        {"key": "TotalRevenue", "value": 1000 + year},
                                        {"key": "NetIncome", "value": 100 + year},
                                    ],
                                    "BAL": [{"key": "TotalEquity", "value": 5000}],
                                },
                            }
                            for year in (2024, 2025, 2026)
                        ],
                    }
                else:
                    raise AssertionError(f"unexpected provider endpoint: {endpoint}")
                return SimpleNamespace(
                    payload=payload,
                    fetched_at=now,
                    raw_payload_id=None,
                )

        settings = IndiaDataSettings(
            indian_api_enabled=True,
            indian_api_base_url="https://dev.indianapi.in",
            indian_api_key="test-key",
        )
        symbols = ["CESC.NS", "COALINDIA.NS", "GAIL.NS"]
        report = IndiaIngestionCoordinator(
            engine=self.engine,
            client=Client(),
            settings=settings,
        ).ensure_coverage(symbols, now, "long_term", {"fundamentals"}, True)

        self.assertEqual(report.provider_calls, 9)
        self.assertEqual(
            [symbol for endpoint, symbol in calls if endpoint == "stock"],
            ["CESC", "COALINDIA", "GAIL"],
        )
        self.assertEqual(
            [symbol for endpoint, symbol in calls if endpoint == "historical_stats"],
            ["CESC", "COALINDIA", "GAIL"],
        )
        self.assertTrue(all(
            report.statuses[f"fundamentals:{symbol.removesuffix('.NS')}"].status == "loaded"
            for symbol in symbols
        ))
        self.assertTrue(any(
            "historical_stats: ProviderError: HTTP 422" in warning
            for warning in report.quality_flags["parser_warnings"]
        ))
        self.assertTrue(any(
            "historical_data: ProviderError: HTTP 422" in warning
            for warning in report.quality_flags["parser_warnings"]
        ))
        repository = CompanyRepository(self.engine)
        for symbol in symbols:
            self.assertIsNotNone(
                repository.latest_snapshot(symbol, known_by=now + timedelta(seconds=1))
            )

    def test_core_fundamentals_refresh_checkpoints_on_budget_exhaustion(self) -> None:
        now = datetime.now(timezone.utc)
        calls: list[tuple[str, str]] = []

        class Client:
            available = True
            raw_payload_repository = None

            def request(self, endpoint, **kwargs):
                params = kwargs.get("params") or {}
                symbol = str(params.get("name") or "")
                calls.append((endpoint, symbol))
                if len(calls) > 1:
                    raise BudgetExhaustedError("IndianAPI daily budget exhausted: used 1/1")
                return SimpleNamespace(
                    payload={
                        "companyName": f"{symbol} Limited",
                        "stockDetailsReusableData": {"marketCap": "100000"},
                        "financials": [
                            {
                                "EndDate": f"{year}-03-31",
                                "Type": "Annual",
                                "FiscalYear": str(year),
                                "stockFinancialMap": {
                                    "INC": [{"key": "TotalRevenue", "value": 1000 + year}],
                                },
                            }
                            for year in (2024, 2025, 2026)
                        ],
                    },
                    fetched_at=now,
                    raw_payload_id=None,
                )

        settings = IndiaDataSettings(
            indian_api_enabled=True,
            indian_api_base_url="https://dev.indianapi.in",
            indian_api_key="test-key",
        )
        coordinator = IndiaIngestionCoordinator(
            engine=self.engine,
            client=Client(),
            settings=settings,
        )
        report = coordinator.ensure_coverage(
            ["CESC.NS", "GAIL.NS"],
            now,
            "long_term",
            {"fundamentals"},
            True,
            core_fundamentals_only=True,
        )

        self.assertEqual(calls, [("stock", "CESC"), ("stock", "GAIL")])
        self.assertEqual(report.provider_calls, 1)
        self.assertEqual(coordinator.pending_company_refreshes(["CESC.NS", "GAIL.NS"]), 1)
        self.assertEqual(
            report.quality_flags["budget"],
            ("IndianAPI daily budget exhausted: used 1/1",),
        )
        self.assertIn("completed records and watermarks were preserved", report.skipped_reason)
        self.assertIsNotNone(
            CompanyRepository(self.engine).latest_snapshot(
                "CESC", known_by=now + timedelta(seconds=1),
            )
        )
        self.assertIsNone(
            CompanyRepository(self.engine).latest_snapshot(
                "GAIL", known_by=now + timedelta(seconds=1),
            )
        )

    def test_repository_adapters_feed_existing_agent_contracts(self) -> None:
        stock = {
            "companyProfile": {"mgIndustry": "Oil & Gas"},
            "stockDetailsReusableData": {"marketCap": "1950000"},
            "financials": [
                {
                    "EndDate": f"{year}-03-31", "Type": "Annual", "FiscalYear": str(year),
                    "stockFinancialMap": {"INC": [
                        {"key": "TotalRevenue", "value": str(900000 + (year - 2024) * 100000)},
                        {"key": "NetIncome", "value": str(70000 + (year - 2024) * 5000)},
                    ]},
                }
                for year in (2024, 2025, 2026)
            ],
        }
        bundle = parse_company(stock, symbol="RELIANCE", fetched_at=self.now)
        company = CompanyRepository(self.engine)
        company.upsert_snapshots(bundle.snapshots)
        company.upsert_financial_periods(bundle.financial_periods)
        holdings = parse_historical_stats({"data": {
            "shareholding_pattern_quarterly": {
                "Promoters": {"Mar 2026": 49.0, "Jun 2026": 50.0},
                "Promoter Pledge": {"Mar 2026": 1.5, "Jun 2026": 1.0},
            }
        }}, symbol="RELIANCE", fetched_at=self.now)
        company.upsert_shareholding(holdings.shareholding)
        transcript = parse_evidence([{
            "id": "call-1", "title": "Q1 earnings call",
            "text": "Management discussed revenue, profit, cash flow, and debt reduction. " * 5,
            "date": "2026-08-10T09:00:00Z", "url": "https://example.test/call-1",
        }], symbol="RELIANCE", kind="transcript", fetched_at=self.now)
        EvidenceRepository(self.engine).upsert(transcript.records)
        MarketRepository(self.engine).upsert_indices([
            IndexLevelRecord(index_code="NIFTY 50", observed_at=self.now - timedelta(days=1), value=25000,
                             fetched_at=self.now, available_at=self.now),
            IndexLevelRecord(index_code="INDIA VIX", observed_at=self.now - timedelta(days=1), value=14,
                             fetched_at=self.now, available_at=self.now),
        ])
        boundary = self.now + timedelta(seconds=1)

        fundamental = IndiaFundamentalAdapter(company).snapshot("RELIANCE.NS", known_by=boundary)
        self.assertIsNotNone(fundamental)
        self.assertEqual(fundamental.market, "INDIA")
        self.assertEqual(fundamental.derived_metrics["latest_revenue"], 1_100_000.0)
        ownership = IndiaOwnershipAdapter(company).overlay("RELIANCE.NS", known_by=boundary)
        self.assertTrue(ownership.has_evidence)
        self.assertEqual(ownership.promoter_holding_change_qoq, 1.0)
        self.assertIsNotNone(IndiaRegimeAdapter(MarketRepository(self.engine)).load(known_by=boundary))
        signals = IndiaStoredEvidenceFeeder(EvidenceRepository(self.engine)).safe_fetch(IngestionRequest(
            ticker="RELIANCE.NS", as_of=boundary, lookback_days=7,
        ))
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].content_type, ContentType.CORPORATE_TRANSCRIPT.value)

    def test_fundamental_adapter_keeps_interim_rows_out_of_annual_series(self) -> None:
        stock = {
            "companyProfile": {"mgSector": "Information Technology"},
            "stockDetailsReusableData": {"marketCap": "100000"},
            "financials": [
                {
                    "EndDate": f"{year}-03-31", "Type": "Annual", "FiscalYear": str(year),
                    "stockFinancialMap": {
                        "INC": [
                            {"key": "TotalRevenue", "value": revenue},
                            {"key": "NetIncome", "value": revenue / 10},
                        ],
                        "BAL": [
                            {"key": "TotalEquity", "value": 500},
                            {"key": "Cash", "value": 100},
                        ],
                        "CAS": [
                            {"key": "CashfromOperatingActivities", "value": ocf},
                            {"key": "CapitalExpenditures", "value": capex},
                        ],
                    },
                }
                for year, revenue, ocf, capex in (
                    (2024, 1000, 120, 20),
                    (2025, 1100, 140, -25),
                    (2026, 1200, 160, 30),
                )
            ] + [
                {
                    "EndDate": "2026-06-30", "Type": "Interim", "FiscalYear": "2027",
                    "stockFinancialMap": {
                        "INC": [{"key": "TotalRevenue", "value": 9999}],
                        "CAS": [
                            {"key": "CashfromOperatingActivities", "value": 999},
                            {"key": "CapitalExpenditures", "value": 1},
                        ],
                    },
                }
            ],
        }
        bundle = parse_company(stock, symbol="RELIANCE", fetched_at=self.now)
        repository = CompanyRepository(self.engine)
        repository.upsert_snapshots(bundle.snapshots)
        repository.upsert_financial_periods(bundle.financial_periods)

        snapshot = IndiaFundamentalAdapter(repository).snapshot(
            "RELIANCE.NS", known_by=self.now + timedelta(seconds=1),
        )

        self.assertEqual(
            sorted(snapshot.derived_metrics["annual_revenue"]),
            ["2024-03-31", "2025-03-31", "2026-03-31"],
        )
        self.assertNotIn("2026-06-30", snapshot.derived_metrics["annual_revenue"])
        self.assertIn("2026-06-30", snapshot.raw_statements["quarterly_income"])
        self.assertEqual(
            snapshot.derived_metrics["annual_free_cash_flow"],
            {"2026-03-31": 130.0, "2025-03-31": 115.0, "2024-03-31": 100.0},
        )
        self.assertEqual(snapshot.derived_metrics["latest_free_cash_flow"], 130.0)
        self.assertEqual(
            snapshot.field_provenance["latest_free_cash_flow"]["source"],
            "derived:annual_operating_cash_flow_less_abs_capex",
        )
        self.assertEqual(
            snapshot.source_freshness["derived_annual_free_cash_flow_periods"],
            ["2024-03-31", "2025-03-31", "2026-03-31"],
        )

    def test_sqlite_backup_and_raw_retention_are_recoverable_and_scoped(self) -> None:
        client_settings = IndiaDataSettings(
            indian_api_enabled=True, indian_api_base_url="https://dev.indianapi.in",
            indian_api_key="test-key", daily_request_budget=0, timeout_seconds=1.0,
        )
        client = IndianApiClient(
            client_settings, storage=self.storage, transport=lambda *_args, **_kwargs: _Response(),
            raw_payload_repository=RawPayloadRepository(self.engine),
        )
        response = client.request("ping")
        with session_scope(self.engine) as session:
            row = session.get(RawPayload, response.raw_payload_id)
            row.fetched_at = self.now - timedelta(days=365)

        backup = backup_sqlite(self.storage, Path(self.temporary.name) / "backup.sqlite")
        self.assertTrue(backup.exists())
        with sqlite3.connect(backup) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM raw_payloads").fetchone()[0], 1)
        restored = restore_sqlite(
            self.storage, backup, destination=Path(self.temporary.name) / "restored.sqlite",
        )
        with sqlite3.connect(restored) as connection:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM raw_payloads").fetchone()[0], 1)

        preview = enforce_raw_retention(
            engine=self.engine, settings=self.storage, ttl_days=180, dry_run=True,
        )
        self.assertEqual(preview["candidates"], 1)
        self.assertTrue(response.raw_path.exists())
        deleted = enforce_raw_retention(
            engine=self.engine, settings=self.storage, ttl_days=180, dry_run=False,
        )
        self.assertEqual(deleted["deleted_rows"], 1)
        self.assertFalse(response.raw_path.exists())

    def test_yfinance_fills_only_official_session_gaps_at_lower_precedence(self) -> None:
        SymbolRepository(self.engine).upsert([SymbolRecord(symbol="SBIN", nse_symbol="SBIN")])
        day_one = datetime(2026, 8, 6, tzinfo=timezone.utc)
        day_two = datetime(2026, 8, 7, tzinfo=timezone.utc)
        PriceRepository(self.engine).upsert_bars([
            PriceBarRecord(symbol="RELIANCE", interval="1d", bar_at=day_one, open=100, high=105, low=99, close=104,
                           source="nse_udiff_bhavcopy", ohlc_source_rank=100),
            PriceBarRecord(symbol="RELIANCE", interval="1d", bar_at=day_two, open=104, high=108, low=103, close=107,
                           source="nse_udiff_bhavcopy", ohlc_source_rank=100),
            PriceBarRecord(symbol="SBIN", interval="1d", bar_at=day_one, open=800, high=810, low=795, close=805,
                           source="nse_udiff_bhavcopy", ohlc_source_rank=100),
        ])
        self.assertEqual(missing_official_sessions(
            self.engine, "SBIN", start=day_one.date(), end=day_two.date()
        ), (day_two.date(),))

        def downloader(*_args, **_kwargs):
            return pd.DataFrame(
                {"Open": [800, 805], "High": [810, 815], "Low": [795, 800],
                 "Close": [805, 812], "Volume": [1000, 1200]},
                index=pd.to_datetime(["2026-08-06", "2026-08-07"]),
            )

        result = fill_isolated_gaps(
            ["SBIN"], start=day_one.date(), end=day_two.date(), engine=self.engine, downloader=downloader,
        )
        self.assertEqual(result["inserted"], 1)
        rows = PriceRepository(self.engine).bars(
            ["SBIN"], "1d", day_two, day_two, as_of=datetime.now(timezone.utc) + timedelta(seconds=1),
        )
        self.assertEqual(rows[0].source, "yfinance_gap_fill")
        self.assertEqual(rows[0].ohlc_source_rank, 10)

        PriceRepository(self.engine).upsert_bars([PriceBarRecord(
            symbol="SBIN", interval="1d", bar_at=day_two,
            open=806, high=816, low=801, close=813, source="nse_udiff_bhavcopy", ohlc_source_rank=100,
        )])
        replaced = PriceRepository(self.engine).bars(
            ["SBIN"], "1d", day_two, day_two, as_of=datetime.now(timezone.utc) + timedelta(seconds=1),
        )[0]
        self.assertEqual(replaced.source, "nse_udiff_bhavcopy")
        self.assertEqual(replaced.close, 813)
        self.assertNotIn("SECONDARY_GAP_FILL", replaced.quality_flags)

    def test_legacy_sec_only_rows_are_repaired_with_explicit_quality_flag(self) -> None:
        PriceRepository(self.engine).upsert_bars([PriceBarRecord(
            symbol="RELIANCE", interval="1d", bar_at=self.now - timedelta(days=1),
            open=100, high=105, low=99, close=104, source="sec_bhavdata", ohlc_source_rank=100,
            available_at=self.now - timedelta(hours=1),
        )])
        preview = repair_sec_only_price_quality(engine=self.engine, dry_run=True)
        self.assertEqual(preview["candidates"], 1)
        result = repair_sec_only_price_quality(engine=self.engine)
        self.assertEqual(result["changed"], 1)
        row = PriceRepository(self.engine).bars(
            ["RELIANCE"], "1d", self.now - timedelta(days=2), self.now,
            as_of=self.now + timedelta(seconds=1),
        )[0]
        self.assertEqual(row.ohlc_source_rank, 80)
        self.assertIn("PRIMARY_BHAVCOPY_OHLC_MISSING", row.quality_flags)


if __name__ == "__main__":
    unittest.main()
