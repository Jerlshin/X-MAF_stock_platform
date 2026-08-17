import unittest
from datetime import datetime, timezone

from investment_research.data.acquisition.feeds.aggregator import UnifiedDataFeeder
from investment_research.contracts.evidence import (
    IngestedSignal,
    IngestionRequest,
)
from tests.sentiment_fixtures import make_ingested_signal


class StaticFeeder:
    def __init__(self, source_name, signals):
        self.source_name = source_name
        self.signals = signals
        self.last_fetch_status = {}

    def safe_fetch(self, _request):
        return list(self.signals)


def signal(
    *,
    source: str,
    source_id: str,
    title: str,
    published_at: datetime,
    credibility: float,
    url: str,
) -> IngestedSignal:
    payload = make_ingested_signal(source_name=source, title=title)
    payload.update(
        {
            "source_id": source_id,
            "published_at": published_at,
            "source_credibility": credibility,
            "canonical_url": url,
        }
    )
    return IngestedSignal.model_validate(payload)


class IngestionDeterminismTests(unittest.TestCase):
    def test_request_resolves_one_immutable_window(self):
        request = IngestionRequest(
            ticker="aaa",
            lookback_days=7,
            as_of=datetime(2026, 7, 24, 23, 59, tzinfo=timezone.utc),
        )
        self.assertEqual(request.ticker, "AAA")
        self.assertEqual(
            request.window_start,
            datetime(2026, 7, 17, 23, 59, tzinfo=timezone.utc),
        )
        self.assertEqual(request.window_end, request.as_of)

    def test_future_items_are_removed_and_duplicate_survivor_is_stable(self):
        low = signal(
            source="low",
            source_id="low-1",
            title="Company raises guidance",
            published_at=datetime(2026, 7, 23, tzinfo=timezone.utc),
            credibility=0.4,
            url="https://example.com/story?utm_source=x",
        )
        high = signal(
            source="high",
            source_id="high-1",
            title="Company raises guidance",
            published_at=datetime(2026, 7, 23, tzinfo=timezone.utc),
            credibility=0.9,
            url="https://example.com/story",
        )
        future = signal(
            source="high",
            source_id="future",
            title="Future story",
            published_at=datetime(2026, 7, 25, tzinfo=timezone.utc),
            credibility=0.9,
            url="https://example.com/future",
        )
        request = IngestionRequest(
            ticker="AAA",
            lookback_days=7,
            as_of=datetime(2026, 7, 24, 23, 59, tzinfo=timezone.utc),
        )

        first = UnifiedDataFeeder(
            [StaticFeeder("low", [low]), StaticFeeder("high", [future, high])]
        ).fetch_all(request)
        second = UnifiedDataFeeder(
            [StaticFeeder("high", [high, future]), StaticFeeder("low", [low])]
        ).fetch_all(request)

        self.assertEqual([item.source_id for item in first], ["high-1"])
        self.assertEqual(
            [item.model_dump(mode="json") for item in first],
            [item.model_dump(mode="json") for item in second],
        )


if __name__ == "__main__":
    unittest.main()
