from __future__ import annotations

from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import multiprocessing
from pathlib import Path

import pytest


pytest.importorskip("sqlalchemy")

from investment_research.platform.settings.storage import StorageSettings, sqlite_database_url
from investment_research.data.store.engine import build_engine, create_schema
from investment_research.data.store.records import PriceBarRecord, SymbolRecord
from investment_research.data.store.repositories import (
    IngestionLeaseRepository,
    PriceRepository,
    SymbolRepository,
)


def _spawn_resolve_symbol(database_path: str, raw_root: str, output) -> None:
    settings = StorageSettings(
        database_url=sqlite_database_url(Path(database_path)),
        sqlite_path=Path(database_path), raw_payload_root=Path(raw_root),
    )
    engine = build_engine(settings)
    try:
        row = SymbolRepository(engine).resolve("RELIANCE.NS")
        output.put(row.symbol if row else None)
    finally:
        engine.dispose()


def _engine(tmp_path: Path):
    path = tmp_path / "india.sqlite"
    settings = StorageSettings(
        database_url=sqlite_database_url(path),
        sqlite_path=path,
        raw_payload_root=tmp_path / "raw",
    )
    engine = build_engine(settings)
    create_schema(engine)
    return engine


def test_schema_enables_sqlite_pragmas(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA journal_mode").scalar_one().casefold() == "wal"
        assert connection.exec_driver_sql("PRAGMA synchronous").scalar_one() == 1


def test_symbol_and_price_round_trip_honors_field_precedence(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    symbols = SymbolRepository(engine)
    prices = PriceRepository(engine)
    symbols.upsert(
        [
            SymbolRecord(
                symbol="RELIANCE",
                nse_symbol="RELIANCE",
                isin="INE002A01018",
                aliases=("RELIANCE.NS",),
            )
        ]
    )
    observed_at = datetime(2026, 8, 7, tzinfo=timezone.utc)
    available_at = observed_at + timedelta(hours=12)
    low_rank = PriceBarRecord(
        symbol="RELIANCE",
        interval="1d",
        bar_at=observed_at,
        open=100.0,
        high=105.0,
        low=99.0,
        close=104.0,
        volume=1_000,
        source="yfinance",
        ohlc_source_rank=10,
        volume_source_rank=10,
        available_at=available_at,
    )
    assert prices.upsert_bars([low_rank]).inserted == 1

    official = PriceBarRecord(
        symbol="RELIANCE",
        interval="daily",
        bar_at=observed_at,
        open=101.0,
        high=106.0,
        low=100.0,
        close=105.0,
        previous_close=100.0,
        volume=2_000,
        turnover=210_000.0,
        source="nse_udiff_bhavcopy",
        ohlc_source_rank=100,
        volume_source_rank=100,
        available_at=available_at,
    )
    assert prices.upsert_bars([official]).updated == 1

    lower_fill = PriceBarRecord(
        symbol="RELIANCE",
        interval="1d",
        bar_at=observed_at,
        open=1.0,
        high=2.0,
        low=0.5,
        close=1.5,
        delivery_quantity=900,
        delivery_percent=45.0,
        source="secondary",
        ohlc_source_rank=1,
        delivery_source_rank=20,
        available_at=available_at,
    )
    assert prices.upsert_bars([lower_fill]).updated == 1

    rows = prices.bars(
        ["RELIANCE.NS"],
        "daily",
        observed_at - timedelta(days=1),
        observed_at + timedelta(days=1),
        as_of=available_at + timedelta(seconds=1),
    )
    assert len(rows) == 1
    assert rows[0].open == 101.0
    assert rows[0].close == 105.0
    assert rows[0].delivery_quantity == 900
    assert rows[0].source == "nse_udiff_bhavcopy"


def test_price_only_history_is_rejected(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    SymbolRepository(engine).upsert([SymbolRecord(symbol="ITC", nse_symbol="ITC")])
    with pytest.raises(ValueError, match="open, high, low, and close"):
        PriceRepository(engine).upsert_bars(
            [
                PriceBarRecord(
                    symbol="ITC",
                    interval="1d",
                    bar_at=datetime.now(timezone.utc),
                    open=None,  # type: ignore[arg-type]
                    high=None,  # type: ignore[arg-type]
                    low=None,  # type: ignore[arg-type]
                    close=450.0,
                    source="indianapi_historical_data",
                )
            ]
        )


def test_writer_lease_can_be_reclaimed_only_after_expiry(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    leases = IngestionLeaseRepository(engine)
    now = datetime(2026, 8, 9, tzinfo=timezone.utc)
    assert leases.acquire("india-refresh", "worker-a", ttl=timedelta(minutes=5), now=now)
    assert not leases.acquire("india-refresh", "worker-b", ttl=timedelta(minutes=5), now=now)
    assert leases.acquire(
        "india-refresh",
        "worker-b",
        ttl=timedelta(minutes=5),
        now=now + timedelta(minutes=6),
    )
    assert not leases.release("india-refresh", "worker-a")
    assert leases.release("india-refresh", "worker-b")


def test_spawned_worker_and_concurrent_readers_open_independent_connections(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    repository = SymbolRepository(engine)
    repository.upsert([SymbolRecord(symbol="RELIANCE", nse_symbol="RELIANCE", aliases=("RELIANCE.NS",))])

    with ThreadPoolExecutor(max_workers=4) as pool:
        reads = [pool.submit(repository.resolve, "RELIANCE.NS") for _ in range(8)]
        repository.upsert([SymbolRecord(symbol="TCS", nse_symbol="TCS")])
    assert all(item.result().symbol == "RELIANCE" for item in reads)

    context = multiprocessing.get_context("spawn")
    output = context.Queue()
    process = context.Process(
        target=_spawn_resolve_symbol,
        args=(str(engine.url.database), str(tmp_path / "raw"), output),
    )
    process.start()
    process.join(timeout=20)
    assert process.exitcode == 0
    assert output.get(timeout=2) == "RELIANCE"
    process.close()
    engine.dispose()
