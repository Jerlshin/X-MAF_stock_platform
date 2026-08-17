"""Deterministic tests for persistent EXA narrative ingestion."""

from __future__ import annotations

import io
import json
import sqlite3
import threading
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests

from investment_research.data.reference.aliases import (
    CompanyAliasStore,
    aliases_from_nse_metadata,
    aliases_from_operator_csv,
    make_alias,
    normalize_entity_text,
)
from investment_research.interfaces.cli.news import main as news_cli_main
from investment_research.data.evidence.domain_policy import DomainPolicy
from investment_research.data.evidence.planner import NewsQueryPlanner, QUERY_VERSION
from investment_research.data.evidence.store import (
    NewsBudgetLedger,
    NewsStore,
    canonicalize_url,
    configured_daily_budget,
)
from investment_research.data.acquisition.web_search.exa import ExaSearchClient
from investment_research.data.acquisition.feeds.feeders.exa import ExaNewsFeeder
from investment_research.contracts.evidence import ContentType, IngestedSignal, IngestionRequest
from investment_research.analysis.sentiment.cascade.tier0_gate import apply_tier0_gate
from investment_research.analysis.sentiment.cascade.tier1_finbert import (
    AnnotatedSignal,
    apply_tier1_finbert,
)
from investment_research.analysis.sentiment.narrative.anchor_builder import (
    build_anchors_from_indices,
)


NOW = datetime(2026, 7, 22, 12, 0, tzinfo=timezone.utc)


def exa_item(
    *,
    result_id: str = "exa-1",
    title: str = "Aarti Pharmalabs reports quarterly earnings",
    url: str = "https://www.reuters.com/business/aarti-results?utm_source=x",
    published: str = "2026-07-21T08:00:00Z",
    text: str = "Aarti Pharmalabs revenue and profit rose after stronger pharmaceutical demand. " * 2,
) -> dict:
    return {
        "id": result_id,
        "title": title,
        "url": url,
        "publishedDate": published,
        "text": text,
        "highlights": ["Aarti Pharmalabs earnings guidance improved."],
    }


class FakeResponse:
    def __init__(self, payload=None, *, status: int = 200, json_error: Exception | None = None):
        self.payload = payload
        self.status = status
        self.json_error = json_error

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(str(self.status))

    def json(self):
        if self.json_error:
            raise self.json_error
        return self.payload


class FakeSession:
    def __init__(self, payload=None, *, status: int = 200, error: Exception | None = None):
        self.payload = payload
        self.status = status
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        return FakeResponse(self.payload, status=self.status)


class ExaMetadataTests(unittest.TestCase):
    def test_response_metadata_cost_rejections_and_cache_accounting(self):
        payload = {
            "requestId": "req-1",
            "searchType": "auto",
            "costDollars": {"total": 0.007},
            "results": [exa_item(), exa_item(result_id="bad", published="not-a-date")],
        }
        session = FakeSession(payload)
        client = ExaSearchClient(api_key="test-key", session=session)
        kwargs = {
            "start_published_date": NOW - timedelta(days=7),
            "end_published_date": NOW,
            "include_text": "Aarti Pharmalabs",
            "exclude_domains": ("example.com",),
            "user_location": "in",
            "max_age_hours": 24,
            "num_results": 10,
            "category": "news",
        }
        first = client.search_with_metadata("Aarti news", **kwargs)
        second = client.search_with_metadata("Aarti news", **kwargs)

        self.assertEqual(first.request_id, "req-1")
        self.assertEqual(first.search_type, "auto")
        self.assertEqual(first.cost_usd, 0.007)
        self.assertEqual(first.raw_result_count, 2)
        self.assertEqual(first.rejection_counts, {"missing_or_invalid_date": 1})
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertEqual(len(session.calls), 1)
        sent = session.calls[0][1]["json"]
        self.assertEqual(sent["includeText"], ["Aarti Pharmalabs"])
        self.assertEqual(sent["excludeDomains"], ["example.com"])
        self.assertEqual(sent["userLocation"], "IN")
        self.assertEqual(sent["maxAgeHours"], 24)

    def test_validation_rejects_bad_search_controls(self):
        client = ExaSearchClient(api_key="test-key", session=FakeSession({"results": []}))
        base = {"start_published_date": NOW - timedelta(days=1), "end_published_date": NOW}
        invalid = [
            ({"include_text": "one two three four five six"}, "five words"),
            ({"user_location": "IND"}, "two-letter"),
            ({"include_domains": ("not-a-domain",)}, "invalid domain"),
            ({"include_domains": ("reuters.com",), "exclude_domains": ("www.reuters.com",)}, "conflict"),
            ({"max_age_hours": -1}, "non-negative"),
            ({"max_age_hours": 1.5}, "non-negative"),
        ]
        for kwargs, message in invalid:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, message):
                client.search("query", **base, **kwargs)
        self.assertEqual(session_calls := len(client.session.calls), 0, session_calls)

    def test_missing_malformed_negative_costs_are_not_invented(self):
        for cost in (None, {"total": "bad"}, {"total": -1}):
            payload = {"results": [], "costDollars": cost}
            client = ExaSearchClient(api_key="key", session=FakeSession(payload), cache_ttl_seconds=0)
            response = client.search_with_metadata(
                "query",
                start_published_date=NOW - timedelta(days=1),
                end_published_date=NOW,
            )
            self.assertIsNone(response.cost_usd)

    def test_invalid_json_http_codes_and_timeout_propagate(self):
        invalid = ExaSearchClient(api_key="key", session=FakeSession({}))
        invalid.session.post = lambda *args, **kwargs: FakeResponse(json_error=ValueError("bad"))
        with self.assertRaisesRegex(ValueError, "valid JSON"):
            invalid.search("query", start_published_date=NOW, end_published_date=NOW)
        for status in (400, 401, 429, 500, 503):
            client = ExaSearchClient(api_key="key", session=FakeSession({}, status=status))
            with self.subTest(status=status), self.assertRaises(requests.HTTPError):
                client.search("query", start_published_date=NOW, end_published_date=NOW)
        client = ExaSearchClient(
            api_key="key",
            session=FakeSession(error=requests.Timeout("network timeout")),
        )
        with self.assertRaises(requests.Timeout):
            client.search("query", start_published_date=NOW, end_published_date=NOW)


class AliasTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = TemporaryDirectory()
        self.db = Path(self.tempdir.name) / "news.sqlite"
        self.store = CompanyAliasStore(self.db)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_unicode_ampersand_legal_suffix_digits_and_boundary_matching(self):
        record = make_alias(
            "360ONE.NS",
            "INDIA",
            "360 ONE WAM Limited",
            aliases=("360 One WAM", "360 ONE"),
            provenance="test",
        )
        self.store.upsert(record)
        resolved = self.store.resolve("360ONE.NS")
        self.assertIn("360 one wam", resolved.aliases)
        self.assertEqual(normalize_entity_text("Larsen & Toubro Ltd."), "larsen and toubro ltd")
        matched = self.store.match_entity(
            resolved,
            "360 ONE WAM quarterly revenue increased",
            contains_financial_keywords=True,
        )
        self.assertTrue(matched.matched)
        false_substring = self.store.match_entity(
            resolved,
            "The code is X360ONEZ and no company is named.",
            contains_financial_keywords=True,
        )
        self.assertFalse(false_substring.matched)

    def test_rename_retains_old_alias_and_duplicate_alias_requires_financial_context(self):
        old = make_alias("AAA", "US", "Café Capital Inc.", provenance="old")
        renamed = make_alias("AAA", "US", "Cafe Holdings Corporation", provenance="new")
        other = make_alias("BBB", "US", "Cafe Capital LLC", provenance="other")
        self.store.upsert_many((old, renamed, other))
        record = self.store.resolve("AAA")
        self.assertIn("cafe capital inc", record.aliases)
        no_context = self.store.match_entity(
            record,
            "Cafe Capital opened a community art space.",
            contains_financial_keywords=False,
        )
        financial = self.store.match_entity(
            record,
            "Cafe Capital revenue and profit increased.",
            contains_financial_keywords=True,
        )
        self.assertFalse(no_context.matched)
        self.assertTrue(financial.matched)

    def test_static_short_symbol_fallback_is_low_confidence(self):
        record = self.store.resolve("LT.NS")
        self.assertEqual(record.distinctiveness, "low")
        self.assertFalse(
            self.store.match_entity(
                record,
                "LT hosted a cultural event.",
                contains_financial_keywords=False,
            ).matched
        )
        self.assertTrue(
            self.store.match_entity(
                record,
                "Larsen & Toubro earnings and order revenue rose.",
                contains_financial_keywords=True,
            ).matched
        )

    def test_aarti_pharmalabs_static_fallback_uses_company_name(self):
        record = self.store.resolve("AARTIPHARM.NS")

        self.assertEqual(record.canonical_name, "Aarti Pharmalabs")
        self.assertIn("aarti pharmalabs", record.aliases)
        self.assertTrue(
            self.store.match_entity(
                record,
                "Aarti Pharmalabs quarterly earnings and revenue increased.",
                contains_financial_keywords=True,
            ).matched
        )

    def test_nse_missing_names_and_operator_csv(self):
        records = aliases_from_nse_metadata(
            {
                "AARTIPHARM.NS": {"company_name": "Aarti Pharmalabs Limited"},
                "MISSING.NS": {"company_name": ""},
            }
        )
        self.assertEqual([record.ticker for record in records], ["AARTIPHARM.NS"])
        operator = Path(self.tempdir.name) / "aliases.csv"
        operator.write_text(
            "ticker,market,canonical_name,aliases,exa_entity_phrase,distinctiveness\n"
            "ITC,INDIA,ITC Limited,Indian Tobacco Company|ITC,,low\n",
            encoding="utf-8",
        )
        imported = aliases_from_operator_csv(operator)
        self.assertEqual(imported[0].ticker, "ITC.NS")
        self.assertIn("indian tobacco company", imported[0].aliases)


class NewsStoreAndPlannerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = TemporaryDirectory()
        self.db = Path(self.tempdir.name) / "news.sqlite"
        self.store = NewsStore(self.db)

    def tearDown(self):
        self.tempdir.cleanup()

    def _upsert(self, ticker: str, *, url: str, seen_at: datetime, body: str = "short"):
        return self.store.upsert_article(
            url=url,
            domain="reuters.com",
            title="Aarti Pharmalabs earnings",
            body=body,
            published_at=NOW - timedelta(days=1),
            ticker=ticker,
            matched_alias="aarti pharmalabs",
            query_class="core",
            credibility=0.8,
            salience=1.0,
            is_english=True,
            is_substantive=True,
            contains_financial_keywords=True,
            entity_distinctiveness="high",
            provider_name="exa",
            provider_id="id",
            seen_at=seen_at,
        )

    def test_url_normalization_multi_ticker_richer_upsert_and_first_seen_pit(self):
        url_a = "http://www.reuters.com:80/story/?utm_source=x&b=2&a=1#fragment"
        url_b = "https://reuters.com/story?a=1&b=2"
        self.assertEqual(canonicalize_url(url_a), canonicalize_url(url_b))
        digest, first_new = self._upsert("AAA", url=url_a, seen_at=NOW, body="thin")
        _, second_new = self._upsert("BBB", url=url_b, seen_at=NOW + timedelta(hours=1), body="richer body" * 30)
        self.assertTrue(first_new)
        self.assertFalse(second_new)
        aaa = self.store.read_articles(
            "AAA", start=NOW - timedelta(days=2), end=NOW, known_by=NOW + timedelta(days=2)
        )[0]
        bbb = self.store.read_articles(
            "BBB", start=NOW - timedelta(days=2), end=NOW, known_by=NOW + timedelta(days=2)
        )[0]
        self.assertEqual(aaa.url_hash, digest)
        self.assertEqual(aaa.first_seen_at, NOW)
        self.assertEqual(bbb.first_seen_at, NOW)
        self.assertGreater(len(aaa.body), len("thin"))
        self.assertEqual(
            self.store.read_articles(
                "AAA", start=NOW - timedelta(days=2), end=NOW, known_by=NOW - timedelta(seconds=1)
            ),
            [],
        )
        NewsStore(self.db)  # idempotent initialization

    def test_checkpoint_empty_success_repeat_wider_gap_and_next_day_overlap(self):
        start = NOW - timedelta(days=7)
        self.store.record_checkpoint(
            ticker="AAA",
            query_class="core",
            query_version=QUERY_VERSION,
            window_start=start,
            window_end=NOW,
            attempted_at=NOW,
            success=True,
        )
        self.assertIsNone(
            self.store.next_query_window(
                ticker="AAA",
                query_class="core",
                query_version=QUERY_VERSION,
                requested_start=start,
                requested_end=NOW,
                now=NOW,
            )
        )
        wider = self.store.next_query_window(
            ticker="AAA",
            query_class="core",
            query_version=QUERY_VERSION,
            requested_start=NOW - timedelta(days=14),
            requested_end=NOW,
            now=NOW,
        )
        self.assertEqual(wider[0], NOW - timedelta(days=14))
        self.assertLess(wider[1], start)
        next_day = NOW + timedelta(days=1)
        overlap = self.store.next_query_window(
            ticker="AAA",
            query_class="core",
            query_version=QUERY_VERSION,
            requested_start=next_day - timedelta(days=7),
            requested_end=next_day,
            now=next_day,
        )
        self.assertEqual(overlap[0], NOW - timedelta(hours=24))
        invalidated = self.store.next_query_window(
            ticker="AAA",
            query_class="core",
            query_version="new-version",
            requested_start=start,
            requested_end=NOW,
            now=NOW,
        )
        self.assertEqual(invalidated, (start, NOW))

    def test_failed_checkpoint_does_not_cover_and_secondary_wider_retry_skips(self):
        start = NOW - timedelta(days=7)
        self.store.record_checkpoint(
            ticker="AAA",
            query_class="guidance_management",
            query_version=QUERY_VERSION,
            window_start=start,
            window_end=NOW,
            attempted_at=NOW,
            success=False,
            error="timeout",
        )
        self.assertEqual(
            self.store.next_query_window(
                ticker="AAA",
                query_class="guidance_management",
                query_version=QUERY_VERSION,
                requested_start=start,
                requested_end=NOW,
                now=NOW,
            ),
            (start, NOW),
        )
        self.store.record_checkpoint(
            ticker="AAA",
            query_class="guidance_management",
            query_version=QUERY_VERSION,
            window_start=start,
            window_end=NOW,
            attempted_at=NOW,
            success=True,
        )
        self.assertIsNone(
            self.store.next_query_window(
                ticker="AAA",
                query_class="guidance_management",
                query_version=QUERY_VERSION,
                requested_start=NOW - timedelta(days=14),
                requested_end=NOW,
                now=NOW,
            )
        )

    def test_planner_rotation_is_stable_and_india_only_class(self):
        india = make_alias("AARTIPHARM.NS", "INDIA", "Aarti Pharmalabs Limited", provenance="test")
        us = make_alias("AAPL", "US", "Apple Inc.", provenance="test")
        planner = NewsQueryPlanner()
        first = planner.plan(india, NOW)
        second = planner.plan(india, NOW)
        self.assertEqual(first, second)
        self.assertEqual(first[0].query_class, "core")
        self.assertEqual(first[0].user_location, "IN")
        us_classes = {
            NewsQueryPlanner.secondary_class(us.ticker, us.market, date(2026, 7, day))
            for day in range(1, 29)
        }
        self.assertNotIn("promoter_ownership", us_classes)
        india_classes = {
            NewsQueryPlanner.secondary_class(india.ticker, india.market, date(2026, 7, day))
            for day in range(1, 29)
        }
        self.assertIn("promoter_ownership", india_classes)
        legacy = NewsQueryPlanner(legacy_mode=True).plan(india, NOW)
        self.assertEqual(len(legacy), 1)
        self.assertEqual(legacy[0].query_class, "legacy")
        low = CompanyAliasStore(self.db).resolve("LT.NS")
        self.assertIsNone(NewsQueryPlanner().plan(low, NOW)[0].include_text)

    def test_corrupt_database_fails_explicitly(self):
        corrupt = Path(self.tempdir.name) / "corrupt.sqlite"
        corrupt.write_bytes(b"not sqlite")
        with self.assertRaises(sqlite3.DatabaseError):
            NewsStore(corrupt)


class BudgetLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = TemporaryDirectory()
        self.db = Path(self.tempdir.name) / "news.sqlite"

    def tearDown(self):
        self.tempdir.cleanup()

    def test_configuration_exact_balance_missing_cost_and_pricing_drift(self):
        self.assertEqual(configured_daily_budget("bad")[0], None)
        self.assertEqual(configured_daily_budget(-1)[0], None)
        self.assertEqual(configured_daily_budget(0)[0], 0.0)
        ledger = NewsBudgetLedger(self.db, daily_budget_usd=0.03)
        first = ledger.reserve(ticker="AAA", query_class="core", now=NOW)
        self.assertIsNotNone(first)
        missing = ledger.settle(first, None, now=NOW)
        self.assertEqual(missing["charged_usd"], 0.01)
        second = ledger.reserve(ticker="AAA", query_class="core", now=NOW)
        drift = ledger.settle(second, 0.015, now=NOW)
        self.assertTrue(drift["pricing_drift"])
        status = ledger.status(now=NOW)
        self.assertAlmostEqual(status["cost_usd"], 0.025)
        self.assertAlmostEqual(status["remaining_usd"], 0.005)
        self.assertIsNone(ledger.reserve(ticker="AAA", query_class="core", now=NOW))

    def test_concurrent_reservations_are_atomic_and_utc_day_resets(self):
        ledger = NewsBudgetLedger(self.db, daily_budget_usd=0.03)
        reservations = []
        lock = threading.Lock()

        def reserve():
            item = ledger.reserve(ticker="AAA", query_class="core", now=NOW)
            with lock:
                reservations.append(item)

        threads = [threading.Thread(target=reserve) for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(item is not None for item in reservations), 3)
        next_day = NOW + timedelta(days=1)
        self.assertIsNotNone(ledger.reserve(ticker="AAA", query_class="core", now=next_day))
        self.assertEqual(ledger.status(now=next_day)["cost_usd"], 0.01)

    def test_stale_reservations_remain_charged(self):
        ledger = NewsBudgetLedger(self.db, daily_budget_usd=0.02)
        reservation = ledger.reserve(ticker="AAA", query_class="core", now=NOW)
        self.assertIsNotNone(reservation)
        status = ledger.status(now=NOW + timedelta(hours=2))
        self.assertEqual(status["cost_usd"], 0.01)
        self.assertEqual(status["pending_reservations"], 0)
        self.assertEqual(status["retained_reservations"], 1)


class FeederReadThroughTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = TemporaryDirectory()
        self.db = Path(self.tempdir.name) / "news.sqlite"
        self.store = NewsStore(self.db)
        self.alias_store = CompanyAliasStore(self.db)
        self.alias_store.upsert(
            make_alias(
                "AARTIPHARM.NS",
                "INDIA",
                "Aarti Pharmalabs Limited",
                provenance="test",
            )
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def _feeder(self, session: FakeSession, *, budget=1.0, api_key="key", enabled=True):
        ledger = NewsBudgetLedger(self.db, daily_budget_usd=budget)
        return ExaNewsFeeder(
            client=ExaSearchClient(api_key=api_key, session=session),
            enabled=enabled,
            store=self.store,
            alias_store=self.alias_store,
            budget_ledger=ledger,
            domain_policy=DomainPolicy.default(),
        )

    def test_identical_scan_uses_zero_paid_calls_and_returns_stored_article(self):
        session = FakeSession(
            {"requestId": "req", "costDollars": {"total": 0.007}, "results": [exa_item()]}
        )
        feeder = self._feeder(session)
        request = IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW, lookback_days=7)
        with patch("investment_research.data.acquisition.feeds.feeders.exa.datetime") as mocked:
            mocked.now.return_value = NOW
            first = feeder.safe_fetch(request)
            first_status = dict(feeder.last_fetch_status)
            second = feeder.safe_fetch(request)
            second_status = dict(feeder.last_fetch_status)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(len(session.calls), 2)  # core + one secondary only on first scan
        self.assertEqual(first_status["remote_call_count"], 2)
        self.assertEqual(second_status["remote_call_count"], 0)
        self.assertEqual(second_status["status"], "cached")
        self.assertAlmostEqual(second_status["utc_day_cost_usd"], 0.014)
        self.assertTrue(all(call[1]["json"]["numResults"] == 10 for call in session.calls))
        self.assertTrue(all(call[1]["json"]["category"] == "news" for call in session.calls))
        self.assertTrue(all(call[1]["json"]["userLocation"] == "IN" for call in session.calls))
        self.assertTrue(all(call[1]["json"]["includeText"] == ["aarti pharmalabs"] for call in session.calls))

    def test_successful_empty_advances_coverage_and_wider_retry_is_core_only(self):
        session = FakeSession({"costDollars": {"total": 0.007}, "results": []})
        feeder = self._feeder(session)
        with patch("investment_research.data.acquisition.feeds.feeders.exa.datetime") as mocked:
            mocked.now.return_value = NOW
            self.assertEqual(feeder.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW, lookback_days=7)), [])
            self.assertEqual(len(session.calls), 2)
            self.assertEqual(feeder.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW, lookback_days=7)), [])
            self.assertEqual(len(session.calls), 2)
            self.assertEqual(feeder.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW, lookback_days=14)), [])
        self.assertEqual(len(session.calls), 3)

    def test_budget_exhaustion_partial_completion_and_missing_key_cache(self):
        session = FakeSession(
            {"costDollars": {"total": 0.007}, "results": [exa_item()]}
        )
        feeder = self._feeder(session, budget=0.01)
        with patch("investment_research.data.acquisition.feeds.feeders.exa.datetime") as mocked:
            mocked.now.return_value = NOW
            signals = feeder.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW, lookback_days=7))
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(len(signals), 1)
        self.assertEqual(feeder.last_fetch_status["status"], "budget-exhausted")

        offline = self._feeder(FakeSession({}), api_key="")
        with patch("investment_research.data.acquisition.feeds.feeders.exa.datetime") as mocked:
            mocked.now.return_value = NOW
            cached = offline.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW, lookback_days=7))
        self.assertEqual(len(cached), 1)
        self.assertEqual(offline.last_fetch_status["status"], "disabled")
        self.assertIn("cached evidence", offline.last_fetch_status["reason"])

    def test_explicit_disable_hides_cache_and_api_error_preserves_cache(self):
        self.store.upsert_article(
            url="https://reuters.com/aarti",
            domain="reuters.com",
            title="Aarti Pharmalabs earnings",
            body="Aarti Pharmalabs revenue and profit rose. " * 3,
            published_at=NOW - timedelta(days=1),
            ticker="AARTIPHARM.NS",
            matched_alias="aarti pharmalabs",
            query_class="core",
            credibility=0.8,
            salience=1.0,
            is_english=True,
            is_substantive=True,
            contains_financial_keywords=True,
            entity_distinctiveness="high",
            provider_name="exa",
            provider_id="stored",
            seen_at=NOW - timedelta(hours=1),
        )
        disabled = self._feeder(FakeSession({}), enabled=False)
        self.assertEqual(disabled.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW)), [])
        self.assertEqual(disabled.last_fetch_status["status"], "disabled")

        failing = self._feeder(FakeSession(error=requests.Timeout("timeout")))
        with patch("investment_research.data.acquisition.feeds.feeders.exa.datetime") as mocked:
            mocked.now.return_value = NOW
            cached = failing.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW))
        self.assertEqual(len(cached), 1)
        self.assertEqual(failing.last_fetch_status["status"], "error")

    def test_cli_status_json_never_exposes_api_headers(self):
        output = io.StringIO()
        with patch.dict("os.environ", {"EXA_API_KEY": "super-secret"}, clear=False):
            with redirect_stdout(output):
                code = news_cli_main(["--db", str(self.db), "status"])
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["status"], "ok")
        self.assertNotIn("super-secret", output.getvalue())
        self.assertNotIn("x-api-key", output.getvalue().lower())

    def test_database_and_budget_failures_stop_before_paid_call(self):
        session = FakeSession({"costDollars": {"total": 0.007}, "results": [exa_item()]})
        feeder = self._feeder(session)
        with patch.object(
            feeder.store,
            "next_query_window",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            with patch("investment_research.data.acquisition.feeds.feeders.exa.datetime") as mocked:
                mocked.now.return_value = NOW
                self.assertEqual(
                    feeder.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW)),
                    [],
                )
        self.assertEqual(len(session.calls), 0)
        self.assertEqual(feeder.last_fetch_status["status"], "error")

        feeder = self._feeder(session)
        with patch.object(
            feeder.budget_ledger,
            "reserve",
            side_effect=sqlite3.OperationalError("ledger unavailable"),
        ):
            with patch("investment_research.data.acquisition.feeds.feeders.exa.datetime") as mocked:
                mocked.now.return_value = NOW
                self.assertEqual(
                    feeder.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW)),
                    [],
                )
        self.assertEqual(len(session.calls), 0)

        unwritable_session = FakeSession({"results": []})
        unwritable = ExaNewsFeeder(
            client=ExaSearchClient(api_key="key", session=unwritable_session),
            enabled=True,
            db_path=self.tempdir.name,
        )
        self.assertEqual(
            unwritable.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", as_of=NOW)),
            [],
        )
        self.assertEqual(unwritable.last_fetch_status["status"], "error")
        self.assertEqual(len(unwritable_session.calls), 0)


class ExaSentimentPathTests(unittest.TestCase):
    @staticmethod
    def _signal(index: int) -> IngestedSignal:
        return IngestedSignal(
            source_id=f"exa-{index}",
            source_name="exa",
            content_type=ContentType.NEWS_SHORT,
            tickers=["AARTIPHARM.NS"],
            published_at=NOW - timedelta(hours=index),
            canonical_url=f"https://reuters.com/aarti/{index}",
            title=f"Aarti Pharmalabs earnings update {index}",
            body="Aarti Pharmalabs revenue, profit, guidance and margins changed materially. " * 3,
            salience=1.0,
            source_credibility=0.8,
            is_ticker_resolved=True,
            is_english=True,
            is_substantive=True,
            contains_financial_keywords=True,
        )

    def test_exa_survives_tier0_finbert_filters_and_builds_canonical_anchor(self):
        signals = [self._signal(index) for index in range(4)]
        survivors, dropped = apply_tier0_gate(signals)
        self.assertEqual(dropped, 0)

        def fake_finbert(_texts):
            return [
                {"label": "positive", "score": 0.90},
                {"label": "negative", "score": 0.91},
                {"label": "neutral", "score": 0.99},
                {"label": "positive", "score": 0.40},
            ]

        with patch(
            "investment_research.analysis.sentiment.cascade.tier1_finbert._get_finbert",
            return_value=fake_finbert,
        ):
            annotated = apply_tier1_finbert(
                survivors,
                "news",
                threshold=0.75,
                enable_dedup=False,
            )
        self.assertEqual([item.finbert_label for item in annotated], ["POS", "NEG"])
        anchors = build_anchors_from_indices(annotated, [0, 99])
        self.assertEqual(len(anchors), 1)
        self.assertEqual(anchors[0].canonical_url, "https://reuters.com/aarti/0")
        self.assertEqual(anchors[0].published_at, NOW)


if __name__ == "__main__":
    unittest.main()
