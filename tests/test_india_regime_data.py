from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine

from investment_research.platform.settings.india_provider import IndiaDataSettings
from investment_research.data.projection.india.india_regime import IndiaRegimeAdapter
from investment_research.data.ingestion.india_coordinator import IndiaIngestionCoordinator
from investment_research.contracts.coverage import ProviderError
from investment_research.data.acquisition.india.parsers.normalized import parse_indices
from investment_research.data.acquisition.india.nse_indices import NseIndexHistoryProvider, NseIndexPayload
from investment_research.data.acquisition.india.parsers.nse_indices import parse_nse_index_history
from investment_research.data.acquisition.india.parsers.rbi_macro import parse_rbi_macro
from investment_research.data.acquisition.india.rbi_dbie import RbiDbieProvider, RbiMacroPayload
from investment_research.data.ingestion.rbi_source_discovery import (
    ExaRbiSourceLocator,
    RBI_DBIE_PORTAL_URL,
)
from investment_research.data.store.engine import create_schema
from investment_research.data.store.records import IndexBarRecord, MacroObservationRecord
from investment_research.data.store.repositories.market import MarketRepository
from investment_research.orchestration.live_runner import load_regime_market_data
from investment_research.analysis.regime.engine import RegimeClassifierEngine


def test_indianapi_index_contract_normalizes_names_exchange_and_ist_timestamp() -> None:
    payload = {
        "indices": [
            {
                "name": "NIFTY50",
                "price": "25,571.25",
                "percentChange": "0.46",
                "netChange": "116.90",
                "tickerId": "I0002",
                "exchangeType": "NSI",
                "date": "2026-02-20",
                "time": "10:01:21",
            },
            {
                "name": "INDIAVIX",
                "price": "14.25",
                "percentChange": "-1.2",
                "netChange": "-0.18",
                "tickerId": "I0011",
                "exchangeType": "NSI",
                "date": "2026-02-20",
                "time": "10:02:00",
            },
        ]
    }
    fetched = datetime(2026, 2, 20, 5, tzinfo=timezone.utc)

    result = parse_indices(payload, fetched_at=fetched, raw_payload_id="raw-1")

    assert [item.index_code for item in result.records] == ["NIFTY 50", "INDIA VIX"]
    assert result.records[0].exchange == "NSE"
    assert result.records[0].observed_at.isoformat() == "2026-02-20T04:31:21+00:00"
    assert result.records[0].source_record_id == "I0002"
    assert result.records[0].value == 25_571.25
    assert result.warnings == ()


def test_indianapi_index_parser_reports_unusable_rows() -> None:
    result = parse_indices(
        {"indices": [{"name": "NIFTY 50"}]},
        fetched_at=datetime(2026, 2, 20, tzinfo=timezone.utc),
    )

    assert result.records == ()
    assert "indices[0]: missing name or value" in result.warnings
    assert "indices: no usable levels" in result.warnings


def test_market_repository_stores_ranked_index_bars_and_point_in_time_macro() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    create_schema(engine)
    repository = MarketRepository(engine)
    fetched = datetime(2026, 2, 20, 18, tzinfo=timezone.utc)
    repository.upsert_index_bars([IndexBarRecord(
        index_code="NIFTY 50", session_date=date(2026, 2, 20),
        open=25_400, high=25_600, low=25_350, close=25_571,
        source="indianapi", source_rank=50, is_provisional=True,
        fetched_at=fetched, available_at=fetched,
    )])
    repository.upsert_index_bars([IndexBarRecord(
        index_code="NIFTY 50", session_date=date(2026, 2, 20),
        open=25_410, high=25_610, low=25_340, close=25_580,
        source="nse_indices", source_rank=100, is_provisional=False,
        fetched_at=fetched + timedelta(hours=1), available_at=fetched + timedelta(hours=1),
    )])
    repository.upsert_macro([MacroObservationRecord(
        series_code="RBI_POLICY_REPO_RATE", observed_at=fetched, value=5.25,
        source="rbi_dbie", fetched_at=fetched, available_at=fetched,
    )])

    early = repository.daily_index_bars(
        "NIFTY 50", fetched - timedelta(days=2), fetched + timedelta(days=1), known_by=fetched,
    )
    complete = repository.daily_index_bars(
        "NIFTY 50", fetched - timedelta(days=2), fetched + timedelta(days=1),
        known_by=fetched + timedelta(hours=2),
    )
    hidden_macro = repository.macro_series(
        ["RBI_POLICY_REPO_RATE"], fetched - timedelta(days=1), fetched + timedelta(days=1),
        known_by=fetched - timedelta(seconds=1),
    )
    visible_macro = repository.macro_series(
        ["RBI_POLICY_REPO_RATE"], fetched - timedelta(days=1), fetched + timedelta(days=1),
        known_by=fetched + timedelta(seconds=1),
    )

    assert early == []
    assert len(complete) == 1
    assert complete[0].source == "nse_indices"
    assert complete[0].is_provisional is False
    assert complete[0].close == 25_580
    assert hidden_macro == []
    assert len(visible_macro) == 1
    assert visible_macro[0].value == 5.25


def test_nse_daily_index_csv_parses_nifty_and_india_vix_ohlc() -> None:
    payload = b"""Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Previous Close,Shares Traded,Turnover (Rs. Cr)\nNIFTY 50,20-02-2026,25400,25610,25340,25580,25454,1000000,25000\nINDIA VIX,20-02-2026,14.10,14.70,13.95,14.25,14.30,,\nNIFTY BANK,20-02-2026,50000,50500,49900,50300,49800,500000,10000\n"""
    fetched = datetime(2026, 2, 20, 14, tzinfo=timezone.utc)

    records, warnings = parse_nse_index_history(payload, fetched_at=fetched)

    assert [item.index_code for item in records] == ["NIFTY 50", "INDIA VIX"]
    assert records[0].session_date == date(2026, 2, 20)
    assert records[0].high == 25_610
    assert records[0].source == "nse_indices"
    assert records[0].is_provisional is False
    assert records[1].volume is None
    assert warnings == ()


def test_nse_provider_uses_archive_fallback_and_rejects_html() -> None:
    class Response:
        def __init__(self, status_code: int, content: bytes):
            self.status_code = status_code
            self.content = content

    calls: list[str] = []

    def transport(url: str, **_kwargs):
        calls.append(url)
        if "archives.nseindia.com" in url:
            return Response(200, b"<html>access denied</html>")
        return Response(200, b"Index Name,Index Date,Open,High,Low,Close\n")

    result = NseIndexHistoryProvider(transport=transport).fetch_day(date(2026, 2, 20))

    assert result is not None
    assert "www.nseindia.com" in result.url
    assert len(calls) == 2


def test_rbi_macro_parser_maps_repo_and_exact_curve_series() -> None:
    payload = b"date,Policy Repo Rate,2 Year Yield,10 Year Yield\n2025-08-01,6.50,6.70,6.90\n2026-02-01,5.25,6.10,6.35\n"
    fetched = datetime(2026, 2, 2, tzinfo=timezone.utc)

    records, warnings = parse_rbi_macro(payload, fetched_at=fetched)

    assert len(records) == 6
    assert {item.series_code for item in records} == {
        "RBI_POLICY_REPO_RATE", "INDIA_GSEC_2Y_YIELD", "INDIA_GSEC_10Y_YIELD",
    }
    assert records[-1].value == 6.35
    assert warnings == ()


def test_rbi_repo_only_export_is_usable_but_marks_curve_incomplete() -> None:
    records, warnings = parse_rbi_macro(
        "date,repo_rate\n2026-02-01,5.25\n",
        fetched_at=datetime(2026, 2, 2, tzinfo=timezone.utc),
    )

    assert len(records) == 1
    assert records[0].series_code == "RBI_POLICY_REPO_RATE"
    assert any("2Y/10Y" in warning for warning in warnings)


def test_rbi_provider_rejects_non_official_domain_and_downloads_pinned_source() -> None:
    try:
        RbiDbieProvider("https://example.com/macro.csv")
        raise AssertionError("non-RBI URL was accepted")
    except ValueError:
        pass

    class Response:
        status_code = 200
        content = b"date,repo_rate\n2026-02-01,5.25\n"
        headers = {"content-type": "text/csv"}

    provider = RbiDbieProvider(
        "https://data.rbi.org.in/export.csv",
        transport=lambda *_args, **_kwargs: Response(),
    )
    result = provider.fetch()

    assert result.content.startswith(b"date")
    assert result.content_type == "text/csv"


def test_exa_rbi_locator_is_domain_bounded_and_discards_search_text() -> None:
    class Client:
        def __init__(self):
            self.kwargs = None
            self.query = None

        def search(self, query, **kwargs):
            self.query = query
            self.kwargs = kwargs
            return [
                SimpleNamespace(
                    title="RBI DBIE portal", url=RBI_DBIE_PORTAL_URL,
                    published_at=datetime(2026, 1, 1, tzinfo=timezone.utc), request_id="exa-shell",
                    text="untrusted portal text", highlights=("untrusted",),
                ),
                SimpleNamespace(
                    title="RBI DBIE export", url="https://data.rbi.org.in/dbie/export.csv",
                    published_at=datetime(2026, 1, 1, tzinfo=timezone.utc), request_id="exa-1",
                    text="untrusted search text", highlights=("untrusted",),
                ),
            ]

    client = Client()
    candidates = ExaRbiSourceLocator(client=client).locate(
        now=datetime(2026, 2, 1, tzinfo=timezone.utc),
    )

    assert RBI_DBIE_PORTAL_URL in client.query
    assert client.kwargs["include_domains"] == ("data.rbi.org.in",)
    assert client.kwargs["num_results"] == 5
    assert len(candidates) == 1
    assert candidates[0].url == "https://data.rbi.org.in/dbie/export.csv"
    assert not hasattr(candidates[0], "text")


def test_coordinator_refreshes_nse_and_rbi_without_indianapi(tmp_path) -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    create_schema(engine)
    now = datetime.now(timezone.utc)

    class NseProvider:
        def fetch_day(self, session_date):
            date_text = session_date.strftime("%d-%m-%Y")
            content = (
                "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value\n"
                f"NIFTY 50,{date_text},25000,25200,24900,25150\n"
                f"INDIA VIX,{date_text},14,15,13,14.5\n"
            ).encode()
            return NseIndexPayload(
                session_date=session_date,
                content=content,
                url=f"https://www.nseindia.com/archive/{session_date.isoformat()}.csv",
                fetched_at=now,
            )

    macro_content = (
        "date,repo_rate,2y_yield,10y_yield\n"
        f"{(now - timedelta(days=200)).date().isoformat()},6.50,6.70,6.90\n"
        f"{(now - timedelta(days=1)).date().isoformat()},5.25,6.10,6.35\n"
    ).encode()

    class RbiProvider:
        def fetch(self):
            return RbiMacroPayload(
                content=macro_content,
                url="https://data.rbi.org.in/dbie/export.csv",
                content_type="text/csv",
                fetched_at=now,
            )

    coordinator = IndiaIngestionCoordinator(
        engine=engine,
        settings=IndiaDataSettings(
            indian_api_enabled=False,
            indian_api_base_url="https://dev.indianapi.in",
            nse_index_backfill_days=126,
            nse_index_max_calls_per_run=1,
        ),
        nse_index_provider=NseProvider(),
        rbi_macro_provider=RbiProvider(),
        raw_payload_root=tmp_path / "raw",
    )
    report = coordinator.ensure_coverage(
        ["RELIANCE.NS"], now, "long_term", {"regime_indices", "regime_macro"}, True,
    )

    assert report.refresh_permitted is True
    assert report.provider_calls == 2
    assert report.statuses["regime_macro"].status == "loaded"
    assert report.statuses["regime_indices"].status == "empty"  # one day is not classifier-ready
    assert report.statuses["regime_indices"].provider_calls == 1
    assert report.statuses["regime_macro"].provider_calls == 1
    assert len(MarketRepository(engine).daily_index_bars(
        "NIFTY 50", now - timedelta(days=10), now, known_by=now + timedelta(seconds=1),
    )) == 1
    assert len(MarketRepository(engine).macro_series(
        ["RBI_POLICY_REPO_RATE"], now - timedelta(days=250), now,
        known_by=now + timedelta(seconds=1),
    )) == 2
    assert len(list((tmp_path / "raw").rglob("*.csv"))) == 2


def test_indianapi_index_timeout_does_not_block_official_nse_refresh(tmp_path) -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    create_schema(engine)
    now = datetime.now(timezone.utc)

    class Client:
        available = True
        raw_payload_repository = None

        def request(self, *_args, **_kwargs):
            raise ProviderError("indices timed out")

    class NseProvider:
        def fetch_day(self, session_date):
            date_text = session_date.strftime("%d-%m-%Y")
            return NseIndexPayload(
                session_date=session_date,
                content=(
                    "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value\n"
                    f"NIFTY 50,{date_text},25000,25200,24900,25150\n"
                    f"INDIA VIX,{date_text},14,15,13,14.5\n"
                ).encode(),
                url=f"https://www.nseindia.com/archive/{session_date.isoformat()}.csv",
                fetched_at=now,
            )

    report = IndiaIngestionCoordinator(
        engine=engine,
        client=Client(),
        settings=IndiaDataSettings(
            indian_api_enabled=True,
            indian_api_base_url="https://dev.indianapi.in",
            indian_api_key="test-key",
            nse_index_backfill_days=126,
            nse_index_max_calls_per_run=1,
        ),
        nse_index_provider=NseProvider(),
        raw_payload_root=tmp_path / "raw",
    ).ensure_coverage(
        [], now, "long_term", {"regime_indices"}, True,
    )

    assert report.provider_calls == 2
    assert any(
        "continuing with official NSE history" in warning
        for warning in report.quality_flags["parser_warnings"]
    )
    assert len(MarketRepository(engine).daily_index_bars(
        "NIFTY 50", now - timedelta(days=10), now,
        known_by=now + timedelta(seconds=1),
    )) == 1


def test_india_adapter_frames_drive_all_regime_subclassifiers() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    create_schema(engine)
    repository = MarketRepository(engine)
    now = datetime(2026, 8, 12, 12, tzinfo=timezone.utc)
    available = now - timedelta(seconds=1)
    index_records = []
    for offset in range(1, 201):
        session = (now - timedelta(days=offset)).date()
        close = 24_000 + (201 - offset) * 10
        index_records.extend([
            IndexBarRecord(
                index_code="NIFTY 50", session_date=session,
                open=close - 5, high=close + 20, low=close - 20, close=close,
                source="nse_indices", fetched_at=available, available_at=available,
            ),
            IndexBarRecord(
                index_code="INDIA VIX", session_date=session,
                open=14, high=15, low=13, close=14 + (offset % 10) / 10,
                source="nse_indices", fetched_at=available, available_at=available,
            ),
        ])
    repository.upsert_index_bars(index_records)
    for observed, repo_rate, two_year, ten_year in (
        (now - timedelta(days=200), 6.50, 6.70, 6.90),
        (now - timedelta(days=1), 5.25, 6.10, 6.35),
    ):
        repository.upsert_macro([
            MacroObservationRecord(
                series_code="RBI_POLICY_REPO_RATE", observed_at=observed, value=repo_rate,
                source="rbi_dbie", fetched_at=available, available_at=available,
            ),
            MacroObservationRecord(
                series_code="INDIA_GSEC_2Y_YIELD", observed_at=observed, value=two_year,
                source="rbi_dbie", fetched_at=available, available_at=available,
            ),
            MacroObservationRecord(
                series_code="INDIA_GSEC_10Y_YIELD", observed_at=observed, value=ten_year,
                source="rbi_dbie", fetched_at=available, available_at=available,
            ),
        ])

    data = IndiaRegimeAdapter(repository).load(known_by=now, include_macro=True)

    assert data is not None
    assert {"Open", "High", "Low", "Close"}.issubset(data.price_frame.columns)
    assert data.macro_frame is not None
    assert data.macro_frame["rate_change_6m"].dropna().iloc[-1] == -1.25
    assert round(data.macro_frame["yield_curve_slope"].dropna().iloc[-1], 8) == 0.25
    result = RegimeClassifierEngine().run(
        as_of_date=now.date().isoformat(), market="INDIA",
        price_frame=data.price_frame, vix_frame=data.vix_frame,
        macro_frame=data.macro_frame,
    )
    assert result.subregime_coverage == 1.0
    assert result.rate_regime == "EASING"
    assert result.macro_growth_regime != "UNKNOWN"


def test_india_regime_runtime_never_falls_through_to_market_data_service() -> None:
    with patch(
        "investment_research.data.projection.india.india_regime.IndiaRegimeAdapter.load",
        return_value=None,
    ), patch(
        "investment_research.orchestration.live_runner.MarketDataService",
        side_effect=AssertionError("India runtime attempted a secondary network/cache provider"),
    ) as service:
        result = load_regime_market_data(
            market="INDIA", as_of_date="2026-08-12",
            include_macro=True, refresh_data=False,
        )

    assert result.price_frame.empty
    assert result.vix_frame.empty
    assert result.source_status["benchmark"] == "missing:india_store"
    service.assert_not_called()
