"""Symbol-sync coordinator behaviour against a temporary store."""

from __future__ import annotations

import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from investment_research.platform.settings.india_provider import IndiaDataSettings
from investment_research.platform.settings.storage import StorageSettings, sqlite_database_url
from investment_research.data.ingestion.symbol_sync import (
    ALL_STOCKS_ENDPOINT,
    SymbolSyncCoordinator,
    sync_symbols,
)
from investment_research.data.acquisition.india.indianapi_client import (
    PROVIDER_NAME,
    IndianApiClient,
    RequestBudget,
)
from investment_research.data.store.base import utc_now
from investment_research.data.store.engine import build_engine, create_schema
from investment_research.data.store.records import SymbolRecord
from investment_research.data.store.repositories.operations import OperationsRepository
from investment_research.data.store.repositories.symbols import SymbolRepository


ALL_STOCKS_PAYLOAD = [
    {
        "id": "S0003051",
        "exchangeCodeNsi": "TCS",
        "exchangeCodeBse": "532540",
        "commonName": "Tata Consultancy Services",
        "mgSector": "Technology",
        "mgIndustry": "Software & Programming",
    },
    {
        "id": "S0000101",
        "exchangeCodeNsi": "ITC",
        "commonName": "ITC Limited",
        "mgSector": "Consumer Staples",
    },
]


class _Response:
    def __init__(self, status_code: int, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = {}

    def json(self):
        return self._payload


class _Transport:
    def __init__(self, script):
        self._script = list(script)
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        item = self._script.pop(0) if self._script else _Response(200, [])
        if isinstance(item, Exception):
            raise item
        return item


class SymbolSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        db = self.tmp / "india.sqlite"
        self.storage = StorageSettings(
            database_url=sqlite_database_url(db),
            sqlite_path=db,
            raw_payload_root=self.tmp / "raw",
        )
        self.engine = build_engine(self.storage)
        create_schema(self.engine)
        # Seed the bhavcopy-derived state: symbols with ISIN but no provider id.
        SymbolRepository(self.engine).upsert(
            [
                SymbolRecord(symbol="TCS", nse_symbol="TCS", isin="INE467B01029"),
                SymbolRecord(symbol="ITC", nse_symbol="ITC", isin="INE154A01025"),
                SymbolRecord(symbol="OLDCO", nse_symbol="OLDCO", isin="INE999Z01011"),
            ]
        )

    def tearDown(self) -> None:
        self.engine.dispose()
        self._tmp.cleanup()

    def _client(self, transport, *, budget: RequestBudget | None = None) -> IndianApiClient:
        return IndianApiClient(
            IndiaDataSettings(
                indian_api_enabled=True,
                indian_api_base_url="https://dev.indianapi.in",
                indian_api_key="test-key",
                timeout_seconds=1.0,
            ),
            storage=self.storage,
            transport=transport,
            budget=budget,
            sleep=lambda _s: None,
            jitter=lambda: 0.5,
        )

    def test_sync_enriches_existing_symbols_without_losing_isin(self) -> None:
        client = self._client(_Transport([_Response(200, ALL_STOCKS_PAYLOAD)]))

        report = SymbolSyncCoordinator(engine=self.engine, client=client).sync()

        self.assertTrue(report.attempted)
        self.assertEqual(report.endpoint_used, ALL_STOCKS_ENDPOINT)
        self.assertEqual(report.parsed, 2)
        self.assertEqual(report.provider_calls, 1)

        tcs = SymbolRepository(self.engine).resolve("TCS")
        self.assertEqual(tcs.indian_api_id, "S0003051")
        self.assertEqual(tcs.sector, "Technology")
        self.assertEqual(tcs.isin, "INE467B01029", "bhavcopy ISIN must survive enrichment")
        self.assertIn("TATA CONSULTANCY SERVICES", tcs.aliases)

    def test_report_counts_coverage_and_names_unresolved_symbols(self) -> None:
        client = self._client(_Transport([_Response(200, ALL_STOCKS_PAYLOAD)]))
        report = SymbolSyncCoordinator(engine=self.engine, client=client).sync()

        self.assertEqual(report.known_symbols, 3)
        self.assertEqual(report.with_provider_id, 2)
        self.assertEqual(report.unresolved, ("OLDCO",))
        self.assertAlmostEqual(report.coverage_percent, 66.67, places=1)

    def test_symbol_resolves_by_provider_id_after_sync(self) -> None:
        client = self._client(_Transport([_Response(200, ALL_STOCKS_PAYLOAD)]))
        SymbolSyncCoordinator(engine=self.engine, client=client).sync()

        resolved = SymbolRepository(self.engine).resolve("S0003051")
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.symbol, "TCS")

    def test_falls_back_to_industry_search_when_all_stocks_is_unusable(self) -> None:
        transport = _Transport(
            [
                _Response(404, {"detail": "not found"}),
                _Response(200, [ALL_STOCKS_PAYLOAD[0]]),
                _Response(200, [ALL_STOCKS_PAYLOAD[1]]),
            ]
        )
        client = self._client(transport)

        report = SymbolSyncCoordinator(engine=self.engine, client=client).sync(
            search_terms=("software", "consumer")
        )

        self.assertEqual(report.endpoint_used, "industry_search")
        self.assertEqual(report.parsed, 2)
        self.assertTrue(any("all_stocks" in warning for warning in report.warnings))

    def test_writes_watermark_and_fetch_log(self) -> None:
        client = self._client(_Transport([_Response(200, ALL_STOCKS_PAYLOAD)]))
        SymbolSyncCoordinator(engine=self.engine, client=client).sync()

        operations = OperationsRepository(self.engine)
        watermark = operations.watermark(PROVIDER_NAME, ALL_STOCKS_ENDPOINT)
        self.assertIsNotNone(watermark)
        self.assertEqual(watermark.status, "loaded")
        self.assertEqual(watermark.consecutive_failures, 0)

        logged = operations.recent_fetches(PROVIDER_NAME)
        self.assertEqual(logged[0]["status"], "loaded")
        self.assertEqual(logged[0]["returned"], 2)

    def test_fresh_watermark_short_circuits_and_makes_no_calls(self) -> None:
        transport = _Transport([_Response(200, ALL_STOCKS_PAYLOAD)])
        client = self._client(transport)
        coordinator = SymbolSyncCoordinator(engine=self.engine, client=client)
        coordinator.sync()
        calls_after_first = len(transport.calls)

        second = coordinator.sync()

        self.assertFalse(second.attempted)
        self.assertIn("fresh", second.skipped_reason)
        self.assertEqual(len(transport.calls), calls_after_first, "warm cache must make zero calls")

    def test_force_overrides_a_fresh_watermark(self) -> None:
        transport = _Transport([_Response(200, ALL_STOCKS_PAYLOAD), _Response(200, ALL_STOCKS_PAYLOAD)])
        client = self._client(transport)
        coordinator = SymbolSyncCoordinator(engine=self.engine, client=client)
        coordinator.sync()
        second = coordinator.sync(force=True)
        self.assertTrue(second.attempted)

    def test_repeated_failures_trip_the_cooldown(self) -> None:
        operations = OperationsRepository(self.engine)
        for _ in range(3):
            operations.record_attempt(
                PROVIDER_NAME, ALL_STOCKS_ENDPOINT, status="error", reason="boom"
            )

        transport = _Transport([_Response(200, ALL_STOCKS_PAYLOAD)])
        report = SymbolSyncCoordinator(engine=self.engine, client=self._client(transport)).sync()

        self.assertFalse(report.attempted)
        self.assertIn("cooldown", report.skipped_reason)
        self.assertEqual(transport.calls, [])

    def test_budget_exhaustion_is_reported_not_raised(self) -> None:
        budget = RequestBudget(daily_limit=1)
        budget.charge(1)
        client = self._client(_Transport([_Response(200, ALL_STOCKS_PAYLOAD)]), budget=budget)

        report = SymbolSyncCoordinator(engine=self.engine, client=client).sync()

        self.assertFalse(report.attempted and report.parsed > 0)
        self.assertIn("Budget", report.skipped_reason)
        watermark = OperationsRepository(self.engine).watermark(PROVIDER_NAME, ALL_STOCKS_ENDPOINT)
        self.assertEqual(watermark.status, "error")

    def test_dry_run_reports_coverage_without_a_client(self) -> None:
        report = sync_symbols(engine=self.engine, client=None, dry_run=True)

        self.assertFalse(report.attempted)
        self.assertEqual(report.known_symbols, 3)
        self.assertEqual(report.with_provider_id, 0)
        self.assertEqual(report.coverage_percent, 0.0)
        self.assertEqual(report.skipped_reason, "dry run")

    def test_dry_run_lists_only_symbols_still_missing_a_provider_id(self) -> None:
        """Status must not imply zero coverage once most rows are enriched."""

        client = self._client(_Transport([_Response(200, ALL_STOCKS_PAYLOAD)]))
        SymbolSyncCoordinator(engine=self.engine, client=client).sync()

        report = sync_symbols(engine=self.engine, client=None, dry_run=True)

        self.assertEqual(report.with_provider_id, 2)
        self.assertEqual(report.unresolved, ("OLDCO",))
        self.assertAlmostEqual(report.coverage_percent, 66.67, places=1)

    def test_report_serializes_to_json_safe_primitives(self) -> None:
        client = self._client(_Transport([_Response(200, ALL_STOCKS_PAYLOAD)]))
        payload = SymbolSyncCoordinator(engine=self.engine, client=client).sync().as_dict()

        import json

        json.dumps(payload)
        self.assertEqual(payload["known_symbols"], 3)
        self.assertEqual(payload["unresolved_total"], 1)


class WatermarkStateTests(unittest.TestCase):
    def test_freshness_and_cooldown_boundaries(self) -> None:
        from investment_research.data.store.repositories.operations import WatermarkState

        now = utc_now()
        fresh = WatermarkState(
            provider="p", endpoint="e", scope_key="*",
            last_attempt_at=now, last_success_at=now, last_complete_at=None,
            consecutive_failures=0, status="loaded", reason="",
        )
        self.assertTrue(fresh.is_fresh(timedelta(days=7), now=now))
        self.assertFalse(fresh.in_cooldown(now=now))

        failing = WatermarkState(
            provider="p", endpoint="e", scope_key="*",
            last_attempt_at=now, last_success_at=None, last_complete_at=None,
            consecutive_failures=3, status="error", reason="boom",
        )
        self.assertFalse(failing.is_fresh(timedelta(days=7), now=now))
        self.assertTrue(failing.in_cooldown(now=now))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
