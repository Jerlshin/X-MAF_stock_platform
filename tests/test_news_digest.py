"""Tests for the recent-developments news digest and Exa summary capability."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from investment_research.data.evidence.store import NewsStore  # noqa: E402
from investment_research.pipeline.assembly.evidence import open_news_store  # noqa: E402
from investment_research.reporting.news_digest import build_news_digest  # noqa: E402


def _seed(store: NewsStore, now: datetime) -> None:
    entries = [
        ("core", "Acme Q2 profit jumps 22% on cloud demand", "acme.com",
         "Acme reported quarterly net profit up 22% year over year, beating estimates."),
        ("orders_deals", "Acme wins $500m government cloud contract", "reuters.com",
         "Acme signed a multi-year contract to supply cloud infrastructure to the government."),
        ("regulatory_legal", "Regulator opens probe into Acme billing", "bloomberg.com",
         "A market regulator has opened a preliminary inquiry into Acme's billing practices."),
        ("analyst_actions", "Broker upgrades Acme to buy, raises target", "moneycontrol.com",
         "A brokerage upgraded Acme to buy from hold and lifted its price target."),
    ]
    for offset, (query_class, title, domain, body) in enumerate(entries):
        store.upsert_article(
            url=f"https://{domain}/news/{offset}",
            domain=domain,
            title=title,
            body=body,
            highlights=(body,),
            published_at=now - timedelta(days=offset + 1),
            ticker="ACME",
            matched_alias="Acme",
            query_class=query_class,
            credibility=0.8,
            salience=1.0,
            is_english=True,
            is_substantive=True,
            contains_financial_keywords=True,
            entity_distinctiveness="high",
            provider_name="exa",
            provider_id=f"id-{offset}",
            provider_metadata={"summary": f"Summary for {title}."} if offset == 0 else None,
            seen_at=now,
        )


def test_build_news_digest_groups_and_extracts(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    store = NewsStore(tmp_path / "news.sqlite")
    _seed(store, now)

    digests = build_news_digest(
        ["ACME"],
        as_of_date=now.date().isoformat(),
        store=open_news_store(store.path),
        lookback_days=45,
    )
    digest = digests["ACME"]
    assert digest.status == "loaded"
    assert digest.has_items
    assert digest.article_count == 4
    assert digest.source_count == 4

    labels = {item.category_label for item in digest.items}
    assert "Earnings & results" in labels
    assert "Orders, deals & partnerships" in labels

    # The seeded summary should be preferred for the earnings item.
    earnings = next(item for item in digest.items if item.category == "core")
    assert earnings.is_summary is True
    assert "Summary for" in earnings.excerpt
    assert earnings.url.startswith("https://")


def test_build_news_digest_reads_readonly_without_write(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    writer = NewsStore(tmp_path / "news.sqlite")
    _seed(writer, now)

    # A read-only handle must never write schema and must still read rows.
    reader = NewsStore.open_readonly(tmp_path / "news.sqlite")
    assert reader.read_only is True
    articles = reader.read_articles(
        "ACME", start=now - timedelta(days=30), end=now, known_by=now
    )
    assert len(articles) == 4

    # The store the pipeline opens is read-only, and shaping works against it.
    opened = open_news_store(tmp_path / "news.sqlite")
    assert opened is not None and opened.read_only is True
    digests = build_news_digest(
        ["ACME"], as_of_date=now.date().isoformat(), store=opened
    )
    assert digests["ACME"].status == "loaded"


def test_build_news_digest_reuses_live_store(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    store = NewsStore(tmp_path / "news.sqlite")
    _seed(store, now)
    # Passing the live store must avoid any path resolution and just work.
    digests = build_news_digest(
        ["ACME"], as_of_date=now.date().isoformat(), store=store
    )
    assert digests["ACME"].status == "loaded"
    assert digests["ACME"].article_count == 4


def test_open_news_store_returns_none_for_a_missing_archive(tmp_path: Path) -> None:
    assert open_news_store(tmp_path / "does_not_exist.sqlite") is None


def test_build_news_digest_handles_missing_store(tmp_path: Path) -> None:
    # A missing archive must produce an explained gap, not an omitted section.
    digests = build_news_digest(
        ["ACME"],
        as_of_date="2026-07-22",
        store=open_news_store(tmp_path / "does_not_exist.sqlite"),
    )
    assert digests["ACME"].status == "unavailable"
    assert digests["ACME"].has_items is False


def test_reporting_cannot_reach_the_news_store_itself() -> None:
    """R6: the renderer holds no path to a database, only a supplied reader."""

    import inspect

    from investment_research.reporting import news_digest

    source = inspect.getsource(news_digest)
    assert "investment_research.data" not in source
    assert "db_path" not in inspect.signature(build_news_digest).parameters


def test_news_article_exposes_summary_from_metadata(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    store = NewsStore(tmp_path / "news.sqlite")
    _seed(store, now)
    articles = store.read_articles(
        "ACME", start=now - timedelta(days=30), end=now, known_by=now
    )
    with_summary = [a for a in articles if a.summary]
    assert with_summary, "expected at least one article to carry an Exa summary"
    assert with_summary[0].summary.startswith("Summary for")


def test_exa_client_requests_summary_when_asked() -> None:
    from investment_research.data.acquisition.web_search.exa import ExaSearchClient

    captured: dict = {}

    class _FakeResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "requestId": "req-1",
                "searchType": "auto",
                "results": [
                    {
                        "id": "r1",
                        "url": "https://example.com/a",
                        "title": "Acme posts record revenue",
                        "publishedDate": "2026-07-20T00:00:00Z",
                        "text": "Acme revenue hit a record this quarter.",
                        "highlights": ["Record revenue this quarter."],
                        "summary": "Acme reported record quarterly revenue.",
                    }
                ],
            }

    class _FakeSession:
        def post(self, url, headers=None, json=None, timeout=None):  # noqa: A002
            captured["payload"] = json
            return _FakeResponse()

    client = ExaSearchClient(api_key="live-key", session=_FakeSession())
    response = client.search_with_metadata(
        "Acme earnings",
        start_published_date=datetime(2026, 7, 1, tzinfo=timezone.utc),
        end_published_date=datetime(2026, 7, 22, tzinfo=timezone.utc),
        summary_query="Summarize key facts about Acme for an investor",
    )
    assert "summary" in captured["payload"]["contents"]
    assert response.results[0].summary == "Acme reported record quarterly revenue."
