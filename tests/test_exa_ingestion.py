"""Network-free tests for EXA budgets, date provenance, discovery, and feeder mapping."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests

from investment_research.data.ownership.discovery import ExaFilingLocator
from investment_research.data.acquisition.web_search.exa import EXA_SEARCH_ENDPOINT, ExaSearchClient
from investment_research.platform.environment import load_project_environment
from investment_research.data.acquisition.feeds.aggregator import UnifiedDataFeeder
from investment_research.data.acquisition.feeds.feeders.exa import ExaNewsFeeder
from investment_research.contracts.evidence import IngestionRequest


NOW = datetime(2026, 7, 21, 12, 0, tzinfo=timezone.utc)


class FakeResponse:
    def __init__(self, payload, *, error: Exception | None = None):
        self.payload = payload
        self.error = error

    def raise_for_status(self):
        if self.error:
            raise self.error

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, payload, *, error: Exception | None = None):
        self.payload = payload
        self.error = error
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResponse(self.payload, error=self.error)


def item(
    *,
    title="RELIANCE reports quarterly earnings",
    url="https://www.reuters.com/business/reliance-results",
    published="2026-07-20T08:00:00Z",
    text="RELIANCE revenue and profit rose with stronger refining margins.",
    result_id="exa-1",
):
    return {
        "id": result_id,
        "title": title,
        "url": url,
        "publishedDate": published,
        "text": text,
        "highlights": ["RELIANCE earnings guidance was updated."],
    }


class ExaSearchClientTests(unittest.TestCase):
    def test_payload_uses_key_dates_domains_timeout_and_result_caps(self):
        session = FakeSession({"requestId": "request-1", "results": [item()]})
        client = ExaSearchClient(api_key="test-key", session=session, cache_ttl_seconds=60)
        results = client.search(
            "Reliance news",
            start_published_date=NOW - timedelta(days=7),
            end_published_date=NOW,
            include_domains=["reuters.com"],
            num_results=999,
            category="news",
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].request_id, "request-1")
        url, call = session.calls[0]
        self.assertEqual(url, EXA_SEARCH_ENDPOINT)
        self.assertEqual(call["headers"]["x-api-key"], "test-key")
        self.assertEqual(call["json"]["numResults"], 25)
        self.assertEqual(call["json"]["includeDomains"], ["reuters.com"])
        self.assertEqual(call["timeout"], (4.0, 15.0))

    def test_missing_invalid_stale_future_and_disallowed_results_are_dropped(self):
        payload = {
            "results": [
                item(result_id="valid"),
                item(result_id="missing", published=None),
                item(result_id="invalid", published="yesterday"),
                item(result_id="stale", published="2026-06-01T00:00:00Z"),
                item(result_id="future", published="2026-07-22T00:00:00Z"),
                item(result_id="scheme", url="javascript:alert(1)"),
                item(result_id="domain", url="https://example.com/article"),
                item(result_id="no-title", title=""),
            ]
        }
        client = ExaSearchClient(api_key="test-key", session=FakeSession(payload))
        results = client.search(
            "Reliance news",
            start_published_date=NOW - timedelta(days=7),
            end_published_date=NOW,
            include_domains=["reuters.com"],
        )
        self.assertEqual([result.result_id for result in results], ["valid"])

    def test_cache_prevents_duplicate_paid_call(self):
        session = FakeSession({"results": [item()]})
        client = ExaSearchClient(api_key="test-key", session=session, cache_ttl_seconds=300)
        kwargs = dict(
            start_published_date=NOW - timedelta(days=7),
            end_published_date=NOW,
        )
        self.assertEqual(len(client.search("Reliance", **kwargs)), 1)
        self.assertEqual(len(client.search("Reliance", **kwargs)), 1)
        self.assertEqual(len(session.calls), 1)

    def test_missing_key_bad_window_and_http_errors_fail_explicitly(self):
        client = ExaSearchClient(api_key="")
        with self.assertRaisesRegex(RuntimeError, "EXA_API_KEY"):
            client.search("x", start_published_date=NOW, end_published_date=NOW)
        client = ExaSearchClient(api_key="test-key", session=FakeSession({"results": []}))
        with self.assertRaisesRegex(ValueError, "must not be after"):
            client.search("x", start_published_date=NOW, end_published_date=NOW - timedelta(days=1))
        error_client = ExaSearchClient(
            api_key="test-key",
            session=FakeSession({}, error=requests.HTTPError("429")),
        )
        with self.assertRaises(requests.HTTPError):
            error_client.search("x", start_published_date=NOW, end_published_date=NOW)


class ExaFeederAndLocatorTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = TemporaryDirectory()
        self.news_db = Path(self.tempdir.name) / "news.sqlite"

    def tearDown(self):
        self.tempdir.cleanup()

    def test_valid_key_enables_feeder_by_default_and_requires_entity_match(self):
        session = FakeSession(
            {
                "results": [
                    item(result_id="relevant"),
                    item(
                        result_id="irrelevant",
                        title="Markets move after policy decision",
                        text="Broad indices advanced without company-specific developments.",
                        url="https://www.reuters.com/markets/policy",
                    ),
                ]
            }
        )
        client = ExaSearchClient(api_key="test-key", session=session)
        self.assertFalse(
            ExaNewsFeeder(client=client, enabled=False, db_path=self.news_db).is_available()
        )

        with patch.dict("os.environ", {}, clear=True):
            self.assertTrue(ExaNewsFeeder(client=client, db_path=self.news_db).is_available())

        feeder = ExaNewsFeeder(client=client, enabled=True, db_path=self.news_db)
        with patch(
            "investment_research.data.acquisition.feeds.feeders.exa.datetime"
        ) as mocked_datetime:
            mocked_datetime.now.return_value = NOW
            signals = feeder._fetch(IngestionRequest(ticker="RELIANCE.NS", as_of=NOW, lookback_days=7))

        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].source_name, "exa")
        self.assertEqual(signals[0].tickers, ["RELIANCE.NS"])
        self.assertEqual(signals[0].published_at, datetime(2026, 7, 20, 8, 0, tzinfo=timezone.utc))

    def test_explicit_false_flag_disables_valid_key_with_precise_reason(self):
        client = ExaSearchClient(api_key="test-key", session=FakeSession({"results": []}))
        with patch.dict("os.environ", {"INVESTMENT_RESEARCH_ENABLE_EXA": "false"}, clear=True):
            feeder = ExaNewsFeeder(client=client, db_path=self.news_db)
        self.assertFalse(feeder.is_available())
        self.assertIn("explicitly disables", feeder.unavailable_reason())

    def test_missing_key_reports_precise_reason(self):
        feeder = ExaNewsFeeder(client=ExaSearchClient(api_key=""), db_path=self.news_db)
        self.assertFalse(feeder.is_available())
        self.assertIn("EXA_API_KEY", feeder.unavailable_reason())

    def test_project_environment_loader_preserves_exported_values(self):
        with TemporaryDirectory() as directory:
            env_path = Path(directory) / "test.env"
            env_path.write_text("EXA_API_KEY=dotenv-key\nEXA_NEWS_INCLUDE_DOMAINS=reuters.com\n", encoding="utf-8")
            with patch.dict("os.environ", {"EXA_API_KEY": "exported-key"}, clear=True):
                self.assertTrue(load_project_environment(env_path))
                self.assertEqual(__import__("os").environ["EXA_API_KEY"], "exported-key")
                self.assertEqual(__import__("os").environ["EXA_NEWS_INCLUDE_DOMAINS"], "reuters.com")

    def test_environment_loader_does_not_break_exported_env_when_file_is_unreadable(self):
        with patch(
            "investment_research.platform.environment.load_dotenv",
            side_effect=PermissionError("blocked"),
        ):
            with patch.dict("os.environ", {"EXA_API_KEY": "exported-key"}, clear=True):
                self.assertFalse(load_project_environment("/unreadable/.env"))
                self.assertEqual(__import__("os").environ["EXA_API_KEY"], "exported-key")

    def test_safe_fetch_degrades_http_error_to_empty(self):
        client = ExaSearchClient(
            api_key="test-key",
            session=FakeSession({}, error=requests.HTTPError("500")),
        )
        feeder = ExaNewsFeeder(client=client, enabled=True, db_path=self.news_db)
        self.assertEqual(feeder.safe_fetch(IngestionRequest(ticker="AAPL", lookback_days=7)), [])

    def test_locator_is_official_domain_bounded_and_discards_snippet_text(self):
        session = FakeSession(
            {
                "requestId": "request-2",
                "results": [
                    item(
                        title="RELIANCE shareholding pattern",
                        url="https://nsearchives.nseindia.com/corporate/shareholding.html",
                        text="Promoter 99.99% -- this search text must not be exposed as data.",
                    )
                ],
            }
        )
        locator = ExaFilingLocator(ExaSearchClient(api_key="test-key", session=session))
        documents = locator.locate(
            ticker="RELIANCE.NS",
            market="INDIA",
            filing_type="shareholding pattern",
            now=NOW,
        )
        self.assertEqual(len(documents), 1)
        self.assertFalse(hasattr(documents[0], "text"))
        self.assertEqual(documents[0].domain, "nsearchives.nseindia.com")
        sent_payload = session.calls[0][1]["json"]
        self.assertIn("nseindia.com", sent_payload["includeDomains"])
        self.assertIn("bseindia.com", sent_payload["includeDomains"])

    def test_aggregator_respects_explicit_empty_feeder_list(self):
        aggregator = UnifiedDataFeeder(feeders=[])
        self.assertEqual(aggregator.fetch_all(IngestionRequest(ticker="AAPL")), [])


if __name__ == "__main__":
    unittest.main()
