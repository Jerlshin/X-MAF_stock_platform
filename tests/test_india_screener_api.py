from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient

from investment_research.interfaces.http import app as app_module
from investment_research.interfaces.http.routers import screener as screener_router
from investment_research.platform.settings.storage import StorageSettings, sqlite_database_url
from investment_research.data.store.repositories.market_screener import screen_stocks, screener_metadata, stock_history
from investment_research.data.store.engine import build_engine, create_schema
from investment_research.data.store.records import PriceBarRecord, SymbolRecord
from investment_research.data.store.repositories import PriceRepository, ScreenerRepository, SymbolRepository


def _engine(tmp_path: Path):
    path = tmp_path / "india-screener.sqlite"
    engine = build_engine(
        StorageSettings(
            database_url=sqlite_database_url(path),
            sqlite_path=path,
            raw_payload_root=tmp_path / "raw",
        )
    )
    create_schema(engine)
    SymbolRepository(engine).upsert(
        [
            SymbolRecord(
                symbol="RELIANCE",
                nse_symbol="RELIANCE",
                company_name="Reliance Industries Ltd.",
                sector="Energy",
            ),
            SymbolRecord(
                symbol="SBIN",
                nse_symbol="SBIN",
                company_name="State Bank of India",
                sector="Financial Services",
            ),
        ]
    )
    dates = [
        datetime(2025, 12, 1, tzinfo=timezone.utc),
        datetime(2026, 8, 6, tzinfo=timezone.utc),
        datetime(2026, 8, 7, tzinfo=timezone.utc),
    ]
    records = []
    for symbol, base in (("RELIANCE", 1400.0), ("SBIN", 800.0)):
        for index, bar_at in enumerate(dates):
            close = base + index * 10
            records.append(
                PriceBarRecord(
                    symbol=symbol,
                    interval="1d",
                    bar_at=bar_at,
                    open=close - 5,
                    high=close + 10,
                    low=close - 10,
                    close=close,
                    previous_close=close - 8,
                    volume=1_000_000 + index,
                    delivery_quantity=500_000,
                    delivery_percent=50.0,
                    source="nse_udiff_bhavcopy",
                )
            )
    PriceRepository(engine).upsert_bars(records)
    ScreenerRepository(engine).materialize(
        snapshot_at=datetime.now(timezone.utc)
    )
    return engine


def test_screener_queries_latest_rows_and_period_history(tmp_path: Path) -> None:
    engine = _engine(tmp_path)

    metadata = screener_metadata(engine)
    assert metadata["symbol_count"] == 2
    assert metadata["price_bar_count"] == 6
    assert metadata["last_date"] == "2026-08-07"

    payload = screen_stocks(
        engine,
        query="bank",
        sort_by="change_percent",
        order="desc",
        limit=20,
    )
    assert payload["count"] == 1
    assert payload["stocks"][0]["symbol"] == "SBIN"
    assert payload["stocks"][0]["close"] == 820.0
    assert payload["stocks"][0]["change_percent"] == pytest.approx(8 / 812 * 100)

    history = stock_history(engine, "RELIANCE.NS", period="6m")
    assert history is not None
    assert history["symbol"] == "RELIANCE"
    assert history["count"] == 2
    assert history["first_date"] == "2026-08-06"
    assert history["bars"][-1]["close"] == 1420.0


def test_screener_api_uses_configured_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine(tmp_path)
    # The engine is resolved inside the screener router, so that is where it
    # must be patched; patching the legacy api shim would bind nothing.
    monkeypatch.setattr(screener_router, "get_engine", lambda: engine)
    client = TestClient(app_module.app)

    listing = client.get("/api/india/screener?q=RELIANCE&limit=10")
    assert listing.status_code == 200
    assert listing.json()["stocks"][0]["symbol"] == "RELIANCE"

    history = client.get("/api/india/stocks/RELIANCE.NS/history?period=6m")
    assert history.status_code == 200
    assert history.json()["count"] == 2

    missing = client.get("/api/india/stocks/UNKNOWN/history")
    assert missing.status_code == 404

    invalid_period = client.get("/api/india/stocks/RELIANCE/history?period=2y")
    assert invalid_period.status_code == 422

    cached = client.get("/api/screener?sector=Energy&min_price=1000")
    assert cached.status_code == 200
    assert cached.json()["items"][0]["symbol"] == "RELIANCE"
    assert cached.json()["items"][0]["stale"] is True

    detail = client.get("/api/screener/RELIANCE.NS")
    assert detail.status_code == 200
    assert detail.json()["symbol"] == "RELIANCE"

    metadata = client.get("/api/screener/metadata")
    assert metadata.status_code == 200
    snapshot_at = datetime.fromisoformat(metadata.json()["snapshot_at"])
    assert datetime.now(timezone.utc) - snapshot_at < timedelta(minutes=1)
