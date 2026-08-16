"""
Network-free unit tests for the ingestion layer.
No real API calls are made — all feeders under test are either mocked inline
or tested through safe_fetch's error-handling contract.
"""
from datetime import datetime, timezone

import pytest

from investment_research.data.acquisition.feeds.aggregator import UnifiedDataFeeder
from investment_research.data.acquisition.feeds.feeders.base import BaseFeeder
from investment_research.contracts.evidence import (
    IngestedSignal,
    IngestionRequest,
    ticker_is_mentioned,
)

_NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)

_BASE_SIGNAL = dict(
    source_id="test-001",
    source_name="TestSource",
    content_type="news_short",
    published_at=_NOW,
    canonical_url="https://example.com/article",
    title="Company beats earnings estimates",
    body="The company reported strong quarterly results.",
    salience=0.8,
    is_ticker_resolved=True,
)


def _signal(**overrides) -> IngestedSignal:
    return IngestedSignal(**{**_BASE_SIGNAL, **overrides})


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------

class TestDeduplication:
    def test_same_headline_different_source_collapses(self):
        a = _signal(source_name="AlpacaNews")
        b = _signal(source_name="YahooFinance")
        result = UnifiedDataFeeder._deduplicate([a, b])
        assert len(result) == 1
        # Premium-first ordering: first occurrence (Alpaca) wins
        assert result[0].source_name == "AlpacaNews"

    def test_distinct_headlines_are_preserved(self):
        a = _signal(title="Company beats earnings estimates")
        b = _signal(source_id="test-002", title="Competitor misses revenue target")
        assert len(UnifiedDataFeeder._deduplicate([a, b])) == 2

    def test_headline_whitespace_normalisation_collapses_variants(self):
        a = _signal(title="Company  beats  earnings  estimates")
        b = _signal(source_id="test-002", title="Company beats earnings estimates")
        assert len(UnifiedDataFeeder._deduplicate([a, b])) == 1

    def test_same_headline_different_content_type_not_deduplicated(self):
        """A news_short and social_post sharing a headline are distinct payloads."""
        a = _signal(content_type="news_short")
        b = _signal(source_id="test-002", content_type="social_post")
        assert len(UnifiedDataFeeder._deduplicate([a, b])) == 2

    def test_empty_stream_returns_empty(self):
        assert UnifiedDataFeeder._deduplicate([]) == []


# ---------------------------------------------------------------------------
# BaseFeeder.safe_fetch contract
# ---------------------------------------------------------------------------

class TestBaseFeederSafeFetch:
    def test_returns_empty_when_unavailable(self):
        class OfflineFeeder(BaseFeeder):
            source_name = "OfflineFeeder"

            def is_available(self) -> bool:
                return False

            def _fetch(self, request):
                raise RuntimeError("should never be called")

        req = IngestionRequest(ticker="AAPL")
        feeder = OfflineFeeder()
        assert feeder.safe_fetch(req) == []
        assert feeder.last_fetch_status["status"] == "unavailable"

    def test_returns_empty_on_network_error(self):
        class BrokenFeeder(BaseFeeder):
            source_name = "BrokenFeeder"

            def _fetch(self, request):
                raise ConnectionError("simulated network failure")

        req = IngestionRequest(ticker="AAPL")
        assert BrokenFeeder().safe_fetch(req) == []

    def test_returns_empty_on_unexpected_exception(self):
        class CrashingFeeder(BaseFeeder):
            source_name = "CrashingFeeder"

            def _fetch(self, request):
                raise ValueError("malformed response")

        req = IngestionRequest(ticker="MSFT")
        assert CrashingFeeder().safe_fetch(req) == []

    def test_returns_payloads_on_success(self):
        class MockFeeder(BaseFeeder):
            source_name = "MockFeeder"

            def _fetch(self, request):
                return [_signal()]

        req = IngestionRequest(ticker="NVDA")
        result = MockFeeder().safe_fetch(req)
        assert len(result) == 1
        assert result[0].source_name == "TestSource"

    def test_ticker_is_upper_cased_by_schema(self):
        """IngestionRequest normalises the ticker to uppercase via @field_validator."""
        req = IngestionRequest(ticker="nvda")
        assert req.ticker == "NVDA"


class TestMarketAwareIngestion:
    def test_india_skips_us_only_sources_and_records_reason(self):
        class CountingFeeder(BaseFeeder):
            def __init__(self, source_name):
                self.source_name = source_name
                self.calls = 0

            def _fetch(self, request):
                self.calls += 1
                return []

        alpaca = CountingFeeder("alpaca")
        fmp = CountingFeeder("fmp")
        yahoo = CountingFeeder("yfinance")
        feeder = UnifiedDataFeeder(feeders=[alpaca, fmp, yahoo])

        feeder.fetch_all(IngestionRequest(ticker="RELIANCE.NS"))

        assert alpaca.calls == 0
        assert fmp.calls == 0
        assert yahoo.calls == 1
        assert feeder.last_source_status["alpaca"]["reason"] == "market_not_supported_for_india_symbol"

    def test_india_suffix_and_company_alias_resolve(self):
        assert ticker_is_mentioned("Reliance Industries reports earnings", "RELIANCE.NS")
        assert ticker_is_mentioned("$TCS raises guidance", "TCS.NS")
