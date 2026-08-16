from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from investment_research.platform.settings.india_provider import IndiaDataSettings, load_india_data_settings
from investment_research.platform.settings.storage import StorageSettings, sqlite_database_url
from investment_research.data.projection.india.india_evidence import IndiaStoredEvidenceFeeder
from investment_research.data.ingestion.coverage import IndiaCoverageReport
from investment_research.data.ingestion.india_coordinator import IndiaIngestionCoordinator
from investment_research.data.ingestion.india_web_evidence import IndiaWebEvidenceIngestor
from investment_research.data.ingestion.scheduler import POST_CLOSE_REQUIREMENTS, build_arg_parser
from investment_research.data.store.engine import build_engine, create_schema
from investment_research.data.store.records import EvidenceRecord, SymbolRecord
from investment_research.data.store.repositories import EvidenceRepository, SymbolRepository
from investment_research.orchestration.live_runner import prepare_india_coverage
from investment_research.contracts.evidence import (
    ContentType,
    IngestedSignal,
    IngestionRequest,
)


class _StaticExaFeeder:
    source_name = "exa"

    def __init__(self, signals: list[IngestedSignal]) -> None:
        self.signals = signals
        self.calls = 0
        self.last_fetch_status = {}

    def safe_fetch(self, _request: IngestionRequest) -> list[IngestedSignal]:
        self.calls += 1
        self.last_fetch_status = {"status": "loaded", "count": len(self.signals), "reason": "fixture"}
        return list(self.signals)


def _repository(tmp_path):
    settings = StorageSettings(
        database_url=sqlite_database_url(tmp_path / "india.sqlite"),
        sqlite_path=tmp_path / "india.sqlite",
        raw_payload_root=tmp_path / "raw",
    )
    engine = build_engine(settings)
    create_schema(engine)
    SymbolRepository(engine).upsert([
        SymbolRecord(
            symbol="RELIANCE",
            nse_symbol="RELIANCE",
            aliases=("RELIANCE.NS",),
            indian_api_id="S0000001",
        ),
    ])
    return engine, EvidenceRepository(engine)


def test_ui_preflight_and_post_close_schedule_request_transcripts() -> None:
    captured: dict[str, object] = {}

    class Coordinator:
        settings = IndiaDataSettings(
            indian_api_enabled=False,
            indian_api_base_url="https://dev.indianapi.in",
        )

        def ensure_coverage(self, symbols, as_of, horizon, requirements, refresh):
            captured.update(
                symbols=symbols,
                as_of=as_of,
                horizon=horizon,
                requirements=requirements,
                refresh=refresh,
            )
            return IndiaCoverageReport(
                symbols=("RELIANCE",),
                as_of=as_of,
                horizon=horizon,
                requirements=tuple(sorted(requirements)),
            )

    report = prepare_india_coverage(
        ["RELIANCE.NS"],
        as_of_date="2026-08-12",
        horizon="long_term",
        refresh=False,
        coordinator=Coordinator(),
    )

    assert "transcripts" in captured["requirements"]
    assert "transcripts" in POST_CLOSE_REQUIREMENTS
    assert report.supplementary_sources["exa"]["status"] == "disabled"


def test_exa_is_explicitly_opt_in_for_india() -> None:
    disabled = load_india_data_settings({})
    enabled = load_india_data_settings({
        "INVESTMENT_RESEARCH_ENABLE_EXA": "true",
        "INDIA_EXA_LOOKBACK_DAYS": "21",
    })

    assert disabled.supplementary_exa_enabled is False
    assert enabled.supplementary_exa_enabled is True
    assert enabled.supplementary_exa_lookback_days == 21


def test_regime_refresh_command_is_exposed() -> None:
    args = build_arg_parser().parse_args(["regime-refresh"])

    assert args.command == "regime-refresh"


def test_peer_refresh_is_cache_only_unless_explicitly_acknowledged() -> None:
    parser = build_arg_parser()
    cache_only = parser.parse_args(["peer-refresh"])
    live = parser.parse_args(["peer-refresh", "--execute-live", "--limit", "25"])

    assert cache_only.command == "peer-refresh"
    assert cache_only.execute_live is False
    assert live.execute_live is True
    assert live.limit == 25


def test_transcript_requirement_fetches_and_persists_concalls(tmp_path) -> None:
    engine, repository = _repository(tmp_path)
    now = datetime.now(timezone.utc)

    class Client:
        available = True
        raw_payload_repository = None

        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def request(self, endpoint, **kwargs):
            self.calls.append((endpoint, kwargs))
            return SimpleNamespace(
                payload=[{
                    "id": "call-1",
                    "title": "Q1 earnings call",
                    "text": "Management discussed revenue, profit, debt and cash flow. " * 4,
                    "date": (now - timedelta(minutes=1)).isoformat(),
                    "url": "https://example.com/reliance-call",
                }],
                fetched_at=now,
                raw_payload_id="raw-call-1",
            )

    client = Client()
    settings = IndiaDataSettings(
        indian_api_enabled=True,
        indian_api_base_url="https://dev.indianapi.in",
        indian_api_key="test-key",
    )
    report = IndiaIngestionCoordinator(
        engine=engine,
        client=client,
        settings=settings,
    ).ensure_coverage(
        ["RELIANCE.NS"],
        now,
        "long_term",
        {"transcripts"},
        True,
    )

    assert [endpoint for endpoint, _kwargs in client.calls] == ["concalls"]
    assert report.provider_calls == 1
    assert report.statuses["transcripts:RELIANCE"].status == "loaded"
    records = repository.signals(
        "RELIANCE",
        now - timedelta(days=7),
        now + timedelta(seconds=1),
        known_by=now + timedelta(seconds=1),
    )
    assert len(records) == 1
    assert records[0].kind == "transcript"
    engine.dispose()


def test_exa_news_is_normalized_pit_safe_deduplicated_and_reused(tmp_path) -> None:
    engine, repository = _repository(tmp_path)
    boundary = datetime(2026, 8, 12, 12, 0, tzinfo=timezone.utc)
    signal = IngestedSignal(
        source_id="exa-result-1",
        source_name="exa",
        content_type=ContentType.NEWS_SHORT,
        tickers=["RELIANCE.NS"],
        published_at=boundary - timedelta(days=1),
        ingested_at=boundary,
        canonical_url="https://example.com/reliance-results/?utm_source=test",
        title="Reliance reports quarterly earnings",
        body=("Reliance revenue and profit increased while debt and cash flow improved. " * 3),
        salience=0.9,
        source_credibility=0.85,
        is_ticker_resolved=True,
        is_english=True,
        is_substantive=True,
        contains_financial_keywords=True,
    )
    feeder = _StaticExaFeeder([signal])
    ingestor = IndiaWebEvidenceIngestor(repository=repository, feeder=feeder)

    first = ingestor.refresh(["RELIANCE.NS"], as_of=boundary, lookback_days=14)
    before_known = repository.signals(
        "RELIANCE", boundary - timedelta(days=14), boundary,
        known_by=boundary - timedelta(seconds=1),
    )
    after_known = repository.signals(
        "RELIANCE", boundary - timedelta(days=14), boundary,
        known_by=boundary + timedelta(seconds=1),
    )
    second = ingestor.refresh(["RELIANCE.NS"], as_of=boundary, lookback_days=14)
    stored_signals = IndiaStoredEvidenceFeeder(repository).safe_fetch(IngestionRequest(
        ticker="RELIANCE.NS",
        as_of=boundary + timedelta(seconds=1),
        lookback_days=14,
    ))

    assert first["RELIANCE.NS"].persisted == 1
    assert before_known == []
    assert len(after_known) == 1
    assert after_known[0].source == "exa"
    assert after_known[0].canonical_url == "https://example.com/reliance-results"
    assert second["RELIANCE.NS"].persisted == 0
    assert second["RELIANCE.NS"].duplicates == 1
    assert len(stored_signals) == 1
    assert stored_signals[0].source_name == "exa"
    assert stored_signals[0].content_type == ContentType.NEWS_SHORT.value
    engine.dispose()


def test_exa_copy_does_not_duplicate_an_official_article(tmp_path) -> None:
    engine, repository = _repository(tmp_path)
    boundary = datetime(2026, 8, 12, 12, 0, tzinfo=timezone.utc)
    repository.upsert([EvidenceRecord(
        id="official-1",
        symbol="RELIANCE",
        kind="news",
        category="news",
        published_at=boundary - timedelta(days=1),
        first_seen_at=boundary - timedelta(hours=2),
        title="Official result update",
        body="Official revenue, profit, earnings and cash flow result details. " * 3,
        canonical_url="https://example.com/result",
        source="indianapi",
        available_at=boundary - timedelta(hours=2),
        fetched_at=boundary - timedelta(hours=2),
    )])
    duplicate = IngestedSignal(
        source_id="exa-duplicate",
        source_name="exa",
        content_type=ContentType.NEWS_SHORT,
        tickers=["RELIANCE.NS"],
        published_at=boundary - timedelta(days=1),
        ingested_at=boundary,
        canonical_url="https://example.com/result?utm_medium=web",
        title="Official result update",
        body="Official revenue, profit, earnings and cash flow result details. " * 3,
        salience=0.8,
        source_credibility=0.8,
        is_ticker_resolved=True,
        is_english=True,
        is_substantive=True,
        contains_financial_keywords=True,
    )

    status = IndiaWebEvidenceIngestor(
        repository=repository,
        feeder=_StaticExaFeeder([duplicate]),
    ).refresh(["RELIANCE.NS"], as_of=boundary, lookback_days=14)["RELIANCE.NS"]

    records = repository.signals(
        "RELIANCE", boundary - timedelta(days=14), boundary,
        known_by=boundary + timedelta(seconds=1),
    )
    assert status.persisted == 0
    assert status.duplicates == 1
    assert len(records) == 1
    assert records[0].source == "indianapi"
    engine.dispose()
