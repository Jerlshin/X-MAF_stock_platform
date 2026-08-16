"""
Per-source field-mapping tests for the data ingestion feeders.

Network-free: every external SDK / HTTP call is monkeypatched or replaced with
a fake client attached directly to the feeder instance. These tests exercise
the ``_fetch`` implementation of each feeder in isolation, verifying that the
native payload shape of each source is correctly normalized into the
:class:`~investment_research.contracts.evidence.IngestedSignal` contract (cf. ``test_pipeline.py``,
which covers the source-agnostic ``BaseFeeder.safe_fetch`` contract and
aggregator dedup logic).
"""
from __future__ import annotations

import types
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pytest

from investment_research.data.acquisition.feeds.feeders.alpaca import AlpacaNewsFeeder
from investment_research.data.acquisition.feeds.feeders.fmp import FMPTranscriptFeeder
from investment_research.data.acquisition.feeds.feeders.reddit import RedditSocialFeeder
from investment_research.data.acquisition.feeds.feeders.yfinance import YFinanceNewsFeeder
from investment_research.contracts.evidence import ContentType, IngestionRequest

_NOW = datetime.now(timezone.utc)


def _req(ticker: str = "NVDA", lookback_days: int = 7) -> IngestionRequest:
    return IngestionRequest(ticker=ticker, lookback_days=lookback_days)


# ===========================================================================
# YFinanceNewsFeeder
# ===========================================================================


class _FakeYFTicker:
    def __init__(self, items: List[dict]) -> None:
        self._items = items

    def get_news(self, count: int):
        return self._items


def _yf_item(
    title: str = "NVIDIA beats on datacenter revenue",
    body: str = "NVIDIA posted record quarterly revenue driven by AI demand.",
    hours_ago: float = 2.0,
    provider_name: str = "Motley Fool",
    url: str = "https://finance.yahoo.com/news/nvda-beats-123.html",
    item_id: str = "uuid-001",
) -> dict:
    ts = (_NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")
    return {
        "content": {
            "title": title,
            "pubDate": ts,
            "provider": {"displayName": provider_name},
            "clickThroughUrl": {"url": url},
            "body": body,
            "id": item_id,
        }
    }


class TestYFinanceNewsFeeder:
    def test_maps_core_fields(self, monkeypatch):
        feeder = YFinanceNewsFeeder()
        item = _yf_item()
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.yfinance.yf.Ticker",
            lambda ticker: _FakeYFTicker([item]),
        )
        signals = feeder._fetch(_req("NVDA"))
        assert len(signals) == 1
        sig = signals[0]
        assert sig.source_name == "yfinance"
        assert sig.content_type == ContentType.NEWS_SHORT
        assert sig.title == "NVIDIA beats on datacenter revenue"
        assert sig.canonical_url == "https://finance.yahoo.com/news/nvda-beats-123.html"
        assert sig.tickers == ["NVDA"]
        assert sig.speaker_name == "Motley Fool"
        assert sig.source_credibility == pytest.approx(0.60)
        assert sig.is_english is True

    def test_headline_ticker_mention_gets_max_salience(self, monkeypatch):
        feeder = YFinanceNewsFeeder()
        item = _yf_item(title="NVDA soars on strong guidance")
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.yfinance.yf.Ticker",
            lambda ticker: _FakeYFTicker([item]),
        )
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.salience == pytest.approx(1.0)
        assert sig.raw_engagement["headline_match"] == 1.0

    def test_no_ticker_mention_gets_baseline_salience(self, monkeypatch):
        feeder = YFinanceNewsFeeder()
        item = _yf_item(
            title="Markets slide broadly amid rate fears",
            body="Broad market weakness with no company-specific catalyst.",
        )
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.yfinance.yf.Ticker",
            lambda ticker: _FakeYFTicker([item]),
        )
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.salience == pytest.approx(0.5)
        assert sig.raw_engagement["headline_match"] == 0.0

    def test_stale_item_dropped_by_cutoff(self, monkeypatch):
        feeder = YFinanceNewsFeeder()
        old_item = _yf_item(hours_ago=24 * 30)  # 30 days old, lookback=7
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.yfinance.yf.Ticker",
            lambda ticker: _FakeYFTicker([old_item]),
        )
        signals = feeder._fetch(_req("NVDA", lookback_days=7))
        assert signals == []

    def test_missing_title_item_skipped(self, monkeypatch):
        feeder = YFinanceNewsFeeder()
        item = _yf_item(title="")
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.yfinance.yf.Ticker",
            lambda ticker: _FakeYFTicker([item]),
        )
        assert feeder._fetch(_req("NVDA")) == []

    def test_missing_click_through_url_falls_back_to_quote_page(self, monkeypatch):
        feeder = YFinanceNewsFeeder()
        item = _yf_item()
        del item["content"]["clickThroughUrl"]
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.yfinance.yf.Ticker",
            lambda ticker: _FakeYFTicker([item]),
        )
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.canonical_url == "https://finance.yahoo.com/quote/NVDA"

    def test_empty_body_falls_back_to_see_full_article(self, monkeypatch):
        feeder = YFinanceNewsFeeder()
        item = _yf_item(body="")
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.yfinance.yf.Ticker",
            lambda ticker: _FakeYFTicker([item]),
        )
        sig = feeder._fetch(_req("NVDA"))[0]
        assert "See full article" in sig.body
        assert sig.is_substantive is False  # too short to be substantive

    def test_non_dict_items_are_ignored(self, monkeypatch):
        feeder = YFinanceNewsFeeder()
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.yfinance.yf.Ticker",
            lambda ticker: _FakeYFTicker(["not-a-dict", None]),
        )
        assert feeder._fetch(_req("NVDA")) == []

    def test_is_available_true_when_yfinance_importable(self):
        assert YFinanceNewsFeeder().is_available() is True


# ===========================================================================
# AlpacaNewsFeeder
# ===========================================================================


class _FakeAlpacaItem:
    """Mimics the alpaca-py News object (attribute access, not dict)."""

    def __init__(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)


class _FakeNewsSet:
    def __init__(self, items: List[_FakeAlpacaItem]) -> None:
        self.news = items


def _alpaca_item(
    headline: str = "NVIDIA Corp raises full-year guidance",
    content: str = "NVIDIA raised guidance citing strong AI accelerator demand across hyperscalers.",
    summary: str = "NVIDIA raises guidance.",
    hours_ago: float = 1.0,
    symbols: Optional[List[str]] = None,
    item_id: str = "alpaca-001",
    url: str = "https://alpaca.markets/news/alpaca-001",
) -> _FakeAlpacaItem:
    return _FakeAlpacaItem(
        headline=headline,
        created_at=_NOW - timedelta(hours=hours_ago),
        updated_at=None,
        summary=summary,
        content=content,
        url=url,
        id=item_id,
        symbols=symbols or ["NVDA"],
        author="Benzinga Newsdesk",
    )


class TestAlpacaNewsFeeder:
    def _feeder_with_fake_client(self, items: List[_FakeAlpacaItem]) -> AlpacaNewsFeeder:
        feeder = AlpacaNewsFeeder()
        feeder._client = types.SimpleNamespace(get_news=lambda req: _FakeNewsSet(items))
        return feeder

    def test_maps_core_fields(self):
        feeder = self._feeder_with_fake_client([_alpaca_item()])
        signals = feeder._fetch(_req("NVDA"))
        assert len(signals) == 1
        sig = signals[0]
        assert sig.source_name == "alpaca"
        assert sig.content_type == ContentType.NEWS_SHORT
        assert sig.source_credibility == pytest.approx(0.85)
        assert sig.speaker_name == "Benzinga Newsdesk"
        assert "NVDA" in sig.tickers
        assert sig.is_ticker_resolved is True

    def test_prefers_content_over_summary_when_longer(self):
        long_content = "A" * 500
        feeder = self._feeder_with_fake_client(
            [_alpaca_item(content=long_content, summary="short")]
        )
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.body == long_content

    def test_prefers_summary_when_content_shorter(self):
        feeder = self._feeder_with_fake_client(
            [_alpaca_item(content="x", summary="a much longer summary body than content")]
        )
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.body == "a much longer summary body than content"

    def test_headline_mention_salience_is_max(self):
        feeder = self._feeder_with_fake_client(
            [_alpaca_item(headline="NVDA guidance raised sharply")]
        )
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.salience == pytest.approx(1.0)

    def test_ticker_always_appended_even_if_not_native(self):
        feeder = self._feeder_with_fake_client([_alpaca_item(symbols=["AMD"])])
        sig = feeder._fetch(_req("NVDA"))[0]
        assert "NVDA" in sig.tickers
        assert "AMD" in sig.tickers

    def test_stale_item_dropped_by_cutoff(self):
        feeder = self._feeder_with_fake_client([_alpaca_item(hours_ago=24 * 30)])
        assert feeder._fetch(_req("NVDA", lookback_days=7)) == []

    def test_missing_headline_skipped(self):
        feeder = self._feeder_with_fake_client([_alpaca_item(headline="")])
        assert feeder._fetch(_req("NVDA")) == []

    def test_no_client_returns_empty(self):
        feeder = AlpacaNewsFeeder()
        feeder._client = None
        assert feeder._fetch(_req("NVDA")) == []

    def test_is_available_false_without_credentials(self, monkeypatch):
        monkeypatch.delenv("ALPACA_API_KEY_ID", raising=False)
        monkeypatch.delenv("ALPACA_API_SECRET_KEY", raising=False)
        feeder = AlpacaNewsFeeder()
        assert feeder.is_available() is False

    def test_is_available_false_for_placeholder_key(self, monkeypatch):
        monkeypatch.setenv("ALPACA_API_KEY_ID", "YOUR_ALPACA_KEY_ID")
        monkeypatch.setenv("ALPACA_API_SECRET_KEY", "YOUR_ALPACA_SECRET")
        feeder = AlpacaNewsFeeder()
        assert feeder.is_available() is False

    def test_dict_shaped_items_also_supported(self):
        """alpaca-py sometimes yields dict-shaped news items across SDK versions."""
        item = {
            "headline": "NVIDIA announces new datacenter chip",
            "created_at": _NOW.isoformat(),
            "summary": "New chip announced.",
            "content": "",
            "url": "https://alpaca.markets/news/dict-001",
            "id": "dict-001",
            "symbols": ["NVDA"],
            "author": "Reuters",
        }
        feeder = self._feeder_with_fake_client([item])  # type: ignore[list-item]
        signals = feeder._fetch(_req("NVDA"))
        assert len(signals) == 1
        assert signals[0].title == "NVIDIA announces new datacenter chip"


# ===========================================================================
# RedditSocialFeeder
# ===========================================================================


class _FakeAuthor:
    def __init__(self, comment_karma: int, link_karma: int, age_days: int) -> None:
        self.comment_karma = comment_karma
        self.link_karma = link_karma
        self.created_utc = (_NOW - timedelta(days=age_days)).timestamp()

    def __str__(self) -> str:
        return "some_redditor"


class _RaisingAuthor:
    """Simulates a suspended/shadowbanned account: attribute access raises."""

    @property
    def comment_karma(self):
        raise RuntimeError("account suspended")


_UNSET = object()


class _FakePost:
    def __init__(
        self,
        post_id: str = "post1",
        title: str = "NVDA to the moon after earnings beat",
        selftext: str = "Just saw the earnings report, NVDA crushed estimates this quarter with huge upside.",
        score: int = 500,
        upvote_ratio: float = 0.95,
        num_comments: int = 120,
        author: Any = _UNSET,
        hours_ago: float = 3.0,
        permalink: str = "/r/wallstreetbets/comments/post1/",
        url: str = "https://reddit.com/post1",
    ) -> None:
        self.id = post_id
        self.title = title
        self.selftext = selftext
        self.score = score
        self.upvote_ratio = upvote_ratio
        self.num_comments = num_comments
        self.author = _FakeAuthor(5000, 1000, 400) if author is _UNSET else author
        self.created_utc = (_NOW - timedelta(hours=hours_ago)).timestamp()
        self.permalink = permalink
        self.url = url


class _FakeSubreddit:
    def __init__(self, posts: List[_FakePost]) -> None:
        self._posts = posts

    def search(self, query: str, sort: str, time_filter: str, limit: int):
        return self._posts


class _FakeReddit:
    def __init__(self, posts_by_sub: Dict[str, List[_FakePost]]) -> None:
        self._posts_by_sub = posts_by_sub

    def subreddit(self, name: str) -> _FakeSubreddit:
        return _FakeSubreddit(self._posts_by_sub.get(name, []))


class TestRedditSocialFeeder:
    def _feeder_with_fake_reddit(self, posts: List[_FakePost]) -> RedditSocialFeeder:
        feeder = RedditSocialFeeder()
        feeder._reddit = _FakeReddit(
            {sub: posts for sub in RedditSocialFeeder.SUBREDDITS}
        )
        return feeder

    def test_maps_core_fields(self, monkeypatch):
        monkeypatch.setattr("investment_research.data.acquisition.feeds.feeders.reddit.time.sleep", lambda *_: None)
        feeder = self._feeder_with_fake_reddit([_FakePost()])
        signals = feeder._fetch(_req("NVDA"))
        # one post returned per subreddit (3 subs) since the fake reddit repeats it
        assert len(signals) == len(RedditSocialFeeder.SUBREDDITS)
        sig = signals[0]
        assert sig.source_name == "reddit"
        assert sig.content_type == ContentType.SOCIAL_POST
        assert sig.source_credibility == pytest.approx(0.40)
        assert sig.speaker_name == "some_redditor"
        assert sig.author_is_low_trust is False
        assert sig.raw_engagement["score"] == 500.0

    def test_high_karma_old_author_is_high_trust(self, monkeypatch):
        monkeypatch.setattr("investment_research.data.acquisition.feeds.feeders.reddit.time.sleep", lambda *_: None)
        post = _FakePost(author=_FakeAuthor(comment_karma=5000, link_karma=1000, age_days=400))
        feeder = self._feeder_with_fake_reddit([post])
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.author_is_low_trust is False

    def test_low_karma_new_author_is_low_trust(self, monkeypatch):
        monkeypatch.setattr("investment_research.data.acquisition.feeds.feeders.reddit.time.sleep", lambda *_: None)
        post = _FakePost(author=_FakeAuthor(comment_karma=1, link_karma=0, age_days=1))
        feeder = self._feeder_with_fake_reddit([post])
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.author_is_low_trust is True

    def test_deleted_author_is_low_trust(self, monkeypatch):
        monkeypatch.setattr("investment_research.data.acquisition.feeds.feeders.reddit.time.sleep", lambda *_: None)
        post = _FakePost(author=None)
        feeder = self._feeder_with_fake_reddit([post])
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.author_is_low_trust is True
        assert sig.speaker_name == "DeletedUser"

    def test_suspended_author_raises_are_handled_as_low_trust(self, monkeypatch):
        monkeypatch.setattr("investment_research.data.acquisition.feeds.feeders.reddit.time.sleep", lambda *_: None)
        post = _FakePost(author=_RaisingAuthor())
        feeder = self._feeder_with_fake_reddit([post])
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.author_is_low_trust is True

    def test_removed_selftext_falls_back_to_link_post_marker(self, monkeypatch):
        monkeypatch.setattr("investment_research.data.acquisition.feeds.feeders.reddit.time.sleep", lambda *_: None)
        post = _FakePost(selftext="[removed]", url="https://reddit.com/link-post")
        feeder = self._feeder_with_fake_reddit([post])
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.body.startswith("[Link post]")
        assert sig.is_substantive is False

    def test_engagement_weight_salience_normalisation(self, monkeypatch):
        monkeypatch.setattr("investment_research.data.acquisition.feeds.feeders.reddit.time.sleep", lambda *_: None)
        # score=0 -> ln(1)*ratio = 0 -> salience 0.0
        post = _FakePost(score=0, upvote_ratio=1.0)
        feeder = self._feeder_with_fake_reddit([post])
        sig = feeder._fetch(_req("NVDA"))[0]
        assert sig.salience == pytest.approx(0.0)

    def test_stale_post_dropped_by_cutoff(self, monkeypatch):
        monkeypatch.setattr("investment_research.data.acquisition.feeds.feeders.reddit.time.sleep", lambda *_: None)
        post = _FakePost(hours_ago=24 * 10)  # 10 days old; reddit caps lookback at 7
        feeder = self._feeder_with_fake_reddit([post])
        assert feeder._fetch(_req("NVDA", lookback_days=7)) == []

    def test_per_subreddit_failure_is_isolated(self, monkeypatch):
        monkeypatch.setattr("investment_research.data.acquisition.feeds.feeders.reddit.time.sleep", lambda *_: None)

        class _PartlyBrokenReddit:
            def subreddit(self, name: str):
                if name == "wallstreetbets":
                    raise RuntimeError("rate limited")
                return _FakeSubreddit([_FakePost(post_id=f"ok-{name}")])

        feeder = RedditSocialFeeder()
        feeder._reddit = _PartlyBrokenReddit()
        signals = feeder._fetch(_req("NVDA"))
        # wallstreetbets raised but stocks/investing still contributed signals
        assert len(signals) == 2

    def test_is_available_false_without_reddit_client(self):
        feeder = RedditSocialFeeder()
        feeder._reddit = None
        assert feeder.is_available() is False


# ===========================================================================
# FMPTranscriptFeeder
# ===========================================================================


class _FakeResponse:
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


_SAMPLE_TRANSCRIPT = """
Operator: Good morning and welcome to the NVIDIA earnings call.

Jensen Huang - Chief Executive Officer: Thank you, operator. This quarter we saw \
record data-center revenue driven by strong AI accelerator demand across every \
major hyperscaler customer we serve.

Colette Kress - Chief Financial Officer: Turning to the financials, revenue grew \
34% year over year with gross margins expanding on favorable product mix.

Question-and-Answer Session

John Analyst - Morgan Stanley - Analyst: Can you quantify the impact of export \
restrictions on next quarter's guidance?

Jensen Huang - Chief Executive Officer: It's hard to quantify at this stage, \
there is a lot of noise in the current environment and we are not in a position \
to comment further on specific regional impacts.
"""


def _fmp_entry(
    content: str = _SAMPLE_TRANSCRIPT,
    date: str = "2026-06-15",
    year: int = 2026,
    quarter: str = "Q2",
) -> dict:
    return {"content": content, "date": date, "year": year, "quarter": quarter}


class TestFMPTranscriptFeeder:
    def _feeder(self, api_key: str = "fake-fmp-key") -> FMPTranscriptFeeder:
        feeder = FMPTranscriptFeeder()
        feeder._api_key = api_key
        return feeder

    def test_maps_core_fields_and_segments_by_speaker(self, monkeypatch):
        feeder = self._feeder()
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.fmp.requests.get",
            lambda *a, **k: _FakeResponse(200, [_fmp_entry()]),
        )
        signals = feeder._fetch(_req("NVDA"))
        assert len(signals) > 0
        assert all(s.content_type == ContentType.CORPORATE_TRANSCRIPT for s in signals)
        assert all(s.source_credibility == pytest.approx(0.90) for s in signals)

        speakers = {s.speaker_role for s in signals}
        assert "CEO" in speakers
        assert "CFO" in speakers

    def test_ceo_segment_gets_high_salience(self, monkeypatch):
        feeder = self._feeder()
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.fmp.requests.get",
            lambda *a, **k: _FakeResponse(200, [_fmp_entry()]),
        )
        signals = feeder._fetch(_req("NVDA"))
        ceo_signals = [s for s in signals if s.speaker_role == "CEO"]
        assert ceo_signals
        assert all(s.salience == pytest.approx(0.95) for s in ceo_signals)

    def test_canonical_url_does_not_leak_api_key(self, monkeypatch):
        feeder = self._feeder(api_key="super-secret-fmp-key")
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.fmp.requests.get",
            lambda *a, **k: _FakeResponse(200, [_fmp_entry()]),
        )
        signals = feeder._fetch(_req("NVDA"))
        assert all("super-secret-fmp-key" not in s.canonical_url for s in signals)

    def test_forbidden_plan_response_degrades_to_empty(self, monkeypatch):
        feeder = self._feeder()
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.fmp.requests.get",
            lambda *a, **k: _FakeResponse(403, {"error": "plan excludes transcripts"}),
        )
        assert feeder._fetch(_req("NVDA")) == []

    def test_empty_content_entry_skipped(self, monkeypatch):
        feeder = self._feeder()
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.fmp.requests.get",
            lambda *a, **k: _FakeResponse(200, [_fmp_entry(content="")]),
        )
        assert feeder._fetch(_req("NVDA")) == []

    def test_max_transcripts_cap_respected(self, monkeypatch):
        feeder = FMPTranscriptFeeder(max_transcripts=1)
        feeder._api_key = "fake-fmp-key"
        entries = [_fmp_entry(quarter="Q1"), _fmp_entry(quarter="Q2")]
        monkeypatch.setattr(
            "investment_research.data.acquisition.feeds.feeders.fmp.requests.get",
            lambda *a, **k: _FakeResponse(200, entries),
        )
        signals = feeder._fetch(_req("NVDA"))
        assert all("Q1" in s.canonical_url for s in signals)

    def test_is_available_false_without_key(self, monkeypatch):
        monkeypatch.delenv("FMP_API_KEY", raising=False)
        feeder = FMPTranscriptFeeder()
        assert feeder.is_available() is False

    def test_is_available_false_for_placeholder_key(self, monkeypatch):
        monkeypatch.setenv("FMP_API_KEY", "YOUR_FMP_API_KEY")
        feeder = FMPTranscriptFeeder()
        assert feeder.is_available() is False

    def test_segment_falls_back_to_single_turn_for_unparseable_text(self):
        feeder = self._feeder()
        segments = feeder._segment("just a wall of text with no speaker labels at all")
        assert len(segments) == 1
        assert segments[0][0] is None  # no speaker identified


# ===========================================================================
# Cross-feeder: safe_fetch degrades gracefully for every real feeder
# ===========================================================================


class TestFeedersSafeFetchIntegration:
    """Each real feeder, invoked through the public safe_fetch contract,
    must never raise even without credentials configured."""

    @pytest.mark.parametrize(
        "feeder_cls",
        [AlpacaNewsFeeder, RedditSocialFeeder, FMPTranscriptFeeder],
    )
    def test_credential_free_feeders_degrade_to_empty(self, feeder_cls, monkeypatch):
        for var in (
            "ALPACA_API_KEY_ID", "ALPACA_API_SECRET_KEY",
            "REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET",
            "FMP_API_KEY",
        ):
            monkeypatch.delenv(var, raising=False)
        feeder = feeder_cls()
        assert feeder.safe_fetch(_req("NVDA")) == []

    def test_yfinance_safe_fetch_never_raises_on_bad_network(self, monkeypatch):
        def _boom(*args, **kwargs):
            raise ConnectionError("simulated DNS failure")

        monkeypatch.setattr("investment_research.data.acquisition.feeds.feeders.yfinance.yf.Ticker", _boom)
        feeder = YFinanceNewsFeeder()
        assert feeder.safe_fetch(_req("NVDA")) == []
