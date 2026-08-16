from __future__ import annotations

import json
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import func, select

from investment_research.platform.settings.storage import StorageSettings, sqlite_database_url
from investment_research.data.fundamental.build_india_price_store import (
    _read_sec_csv,
    parse_status,
    stage_finalize,
    stage_parse,
)
from investment_research.data.fundamental.download_india_nse_data import DownloadTarget
from investment_research.data.ingestion.bhavcopy_importer import (
    PRIMARY_BHAVCOPY_SOURCE_RANK,
    SEC_BHAVDATA_OHLC_SOURCE_RANK,
    _bar_row,
    import_bhavcopy_price_store,
    verify_database_import,
    verify_price_store,
)
from investment_research.data.ingestion import india_pipeline as pipeline_module
from investment_research.data.ingestion.india_pipeline import (
    Checkpoint,
    ensure_database_schema,
    verify_download_stage,
)
from investment_research.data.store.engine import build_engine, create_schema
from investment_research.data.store.models import PriceBar, QualityAudit


def _price_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-08-06", "2026-08-07"]),
            "symbol": ["RELIANCE", "ITC"],
            "isin": ["INE002A01018", "INE154A01025"],
            "open": [1400.0, 410.0],
            "high": [1425.0, 416.0],
            "low": [1390.0, 405.0],
            "close": [1420.0, 414.0],
            "adj_open": [1400.0, 410.0],
            "adj_high": [1425.0, 416.0],
            "adj_low": [1390.0, 405.0],
            "adj_close": [1420.0, 414.0],
            "adj_factor": [1.0, 1.0],
            "prev_close": [1395.0, 408.0],
            "volume": [1_000_000.0, 2_000_000.0],
            "turnover": [1_420_000_000.0, 828_000_000.0],
            "delivery_qty": [500_000.0, 800_000.0],
            "delivery_pct": [50.0, 40.0],
            "source": ["nse_udiff_bhavcopy", "nse_udiff_bhavcopy"],
        }
    )


def _temp_engine(tmp_path: Path):
    db_path = tmp_path / "india.sqlite"
    engine = build_engine(
        StorageSettings(
            database_url=sqlite_database_url(db_path),
            sqlite_path=db_path,
            raw_payload_root=tmp_path / "raw_payloads",
        )
    )
    create_schema(engine)
    return engine


def test_importer_ranks_primary_bhavcopy_above_sec_only_ohlc() -> None:
    fetched_at = datetime(2026, 8, 11, tzinfo=timezone.utc)
    base = {
        "date": "2026-08-07", "symbol": "RELIANCE", "open": 1400,
        "high": 1425, "low": 1390, "close": 1420, "volume": 1_000_000,
    }
    primary = _bar_row({**base, "source": "nse_udiff_bhavcopy"}, fetched_at=fetched_at)
    sec_only = _bar_row({**base, "source": "sec_bhavdata"}, fetched_at=fetched_at)

    assert primary["ohlc_source_rank"] == PRIMARY_BHAVCOPY_SOURCE_RANK
    assert primary["quality_flags"] == []
    assert sec_only["ohlc_source_rank"] == SEC_BHAVDATA_OHLC_SOURCE_RANK
    assert "PRIMARY_BHAVCOPY_OHLC_MISSING" in sec_only["quality_flags"]


def test_download_verification_respects_product_start_and_exchange_sessions(
    tmp_path: Path, monkeypatch,
) -> None:
    bhav_path = tmp_path / "bhav.zip"
    with zipfile.ZipFile(bhav_path, "w") as archive:
        archive.writestr("bhav.csv", "symbol,close\nRELIANCE,100\n")
    targets = [
        DownloadTarget(date(2019, 8, 22), ("fixture",), bhav_path, "bhavcopy", "zip"),
        DownloadTarget(date(2019, 8, 22), ("fixture",), tmp_path / "sec-before.csv", "sec_bhavdata", "csv"),
        DownloadTarget(date(2019, 8, 23), ("fixture",), tmp_path / "sec-no-session.csv", "sec_bhavdata", "csv"),
    ]
    monkeypatch.setattr(pipeline_module, "_build_targets", lambda *_args: targets)
    args = type("Args", (), {"start": "2019-08-22", "end": "2019-08-23"})()

    result = verify_download_stage(args, tmp_path, max_missing_percent=0.0)

    sec = result["kinds"]["sec_bhavdata"]
    assert sec["requested"] == 2
    assert sec["applicable"] == 0
    assert sec["out_of_scope"] == 2


def test_sec_bhavdata_parser_accepts_xlsx_payload_with_csv_name(tmp_path: Path) -> None:
    path = tmp_path / "sec_bhavdata_full_08082022.csv"
    headers = [
        "SYMBOL",
        " SERIES",
        " DATE1",
        " PREV_CLOSE",
        " OPEN_PRICE",
        " HIGH_PRICE",
        " LOW_PRICE",
        " LAST_PRICE",
        " CLOSE_PRICE",
        " AVG_PRICE",
        " TTL_TRD_QNTY",
        " TURNOVER_LACS",
        " NO_OF_TRADES",
        " DELIV_QTY",
        " DELIV_PER",
    ]
    shared = headers + ["RELIANCE", " EQ", " 08-Aug-2022"]
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{value}</t></si>" for value in shared)
        + "</sst>"
    )
    header_cells = "".join(
        f'<c r="{chr(65 + index)}1" t="s"><v>{index}</v></c>'
        for index in range(len(headers))
    )
    row_values = [
        ("A2", "s", len(headers)),
        ("B2", "s", len(headers) + 1),
        ("C2", "s", len(headers) + 2),
        ("D2", "n", 1395.0),
        ("E2", "n", 1400.0),
        ("F2", "n", 1425.0),
        ("G2", "n", 1390.0),
        ("H2", "n", 1418.0),
        ("I2", "n", 1420.0),
        ("J2", "n", 1410.0),
        ("K2", "n", 1_000_000),
        ("L2", "n", 14_200.0),
        ("M2", "n", 5_000),
        ("N2", "n", 500_000),
        ("O2", "n", 50.0),
    ]
    data_cells = "".join(
        f'<c r="{reference}"{f" t={chr(34)}s{chr(34)}" if kind == "s" else ""}><v>{value}</v></c>'
        for reference, kind, value in row_values
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData><row r="1">{header_cells}</row><row r="2">{data_cells}</row></sheetData>'
        "</worksheet>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("xl/sharedStrings.xml", shared_xml)
        archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)

    parsed = _read_sec_csv(path)

    assert parsed is not None
    assert parsed["symbol"].tolist() == ["RELIANCE"]
    assert parsed.iloc[0]["date"].date().isoformat() == "2022-08-08"
    assert parsed.iloc[0]["close"] == 1420.0
    assert parsed.iloc[0]["delivery_qty"] == 500_000
    assert parsed.iloc[0]["delivery_pct"] == 50.0
    assert parsed.iloc[0]["source"] == "sec_bhavdata"


def test_checkpoint_verifies_before_skipping_and_preserves_interruption(tmp_path: Path) -> None:
    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint = Checkpoint(checkpoint_path, {"range": "fixture"})
    calls = {"action": 0}

    def action():
        calls["action"] += 1
        return {"artifact": "ready"}

    assert checkpoint.run_stage("download", action, lambda: {"valid": True}) == {"valid": True}
    assert checkpoint.run_stage("download", action, lambda: {"valid": True}) == {"valid": True}
    assert calls["action"] == 1

    def interrupted():
        checkpoint.update_running("parse", {"done": 12})
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        checkpoint.run_stage("parse", interrupted, lambda: {})
    restored = Checkpoint(checkpoint_path, {"range": "fixture"})
    assert restored.stage("parse")["status"] == "interrupted"
    assert restored.stage("parse")["details"]["done"] == 12


def test_custom_parse_and_finalize_stages_are_checkpointable(tmp_path: Path) -> None:
    raw_bhavcopy = tmp_path / "raw" / "raw_bhavcopy"
    raw_sec = tmp_path / "raw" / "raw_sec_bhavdata"
    shard_dir = tmp_path / "stores" / "_shards"
    manifest = tmp_path / "stores" / "_parse_manifest.json"
    raw_bhavcopy.mkdir(parents=True)
    raw_sec.mkdir(parents=True)

    csv_path = tmp_path / "udiff.csv"
    pd.DataFrame(
        {
            "TradDt": ["2026-08-07"],
            "TckrSymb": ["RELIANCE"],
            "SctySrs": ["EQ"],
            "OpnPric": [1400.0],
            "HghPric": [1425.0],
            "LwPric": [1390.0],
            "ClsPric": [1420.0],
            "PrvsClsgPric": [1395.0],
            "TtlTradgVol": [1_000_000],
            "TtlTrfVal": [1_420_000_000.0],
            "ISIN": ["INE002A01018"],
        }
    ).to_csv(csv_path, index=False)
    zip_path = raw_bhavcopy / "BhavCopy_NSE_CM_0_0_0_20260807_F_0000.csv.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.write(csv_path, arcname="BhavCopy_NSE_CM_0_0_0_20260807_F_0000.csv")

    status = stage_parse(
        30,
        raw_bhavcopy=raw_bhavcopy,
        raw_sec=raw_sec,
        shard_dir=shard_dir,
        manifest_path=manifest,
    )
    assert status["complete"]
    assert status["done"] == 1
    assert parse_status(
        raw_bhavcopy=raw_bhavcopy,
        raw_sec=raw_sec,
        shard_dir=shard_dir,
        manifest_path=manifest,
    )["pending"] == 0

    output = tmp_path / "stores"
    summary = stage_finalize(shard_dir=shard_dir, out_dir=output)
    assert summary["rows"] == 1
    assert verify_price_store(output / "bhavcopy_prices.parquet")["rows"] == 1

    # After cleanup, a later range can build fresh shards and merge them into
    # the retained durable store without losing the earlier date.
    for shard in shard_dir.glob("shard_*.parquet"):
        shard.unlink()
    manifest.unlink()
    zip_path.unlink()
    incremental = pd.DataFrame(
        {
            "TradDt": ["2026-08-10"],
            "TckrSymb": ["RELIANCE"],
            "SctySrs": ["EQ"],
            "OpnPric": [1420.0],
            "HghPric": [1440.0],
            "LwPric": [1410.0],
            "ClsPric": [1435.0],
            "PrvsClsgPric": [1420.0],
            "TtlTradgVol": [900_000],
            "TtlTrfVal": [1_290_000_000.0],
            "ISIN": ["INE002A01018"],
        }
    )
    incremental_zip = raw_bhavcopy / "BhavCopy_NSE_CM_0_0_0_20260810_F_0000.csv.zip"
    with zipfile.ZipFile(incremental_zip, "w") as archive:
        archive.writestr(
            incremental_zip.name.removesuffix(".zip"),
            incremental.to_csv(index=False),
        )
    assert stage_parse(
        30,
        raw_bhavcopy=raw_bhavcopy,
        raw_sec=raw_sec,
        shard_dir=shard_dir,
        manifest_path=manifest,
    )["complete"]
    incremental_summary = stage_finalize(shard_dir=shard_dir, out_dir=output)
    assert incremental_summary["existing_rows_merged"] == 1
    assert verify_price_store(output / "bhavcopy_prices.parquet")["rows"] == 2


def test_database_import_resumes_after_a_committed_batch(tmp_path: Path) -> None:
    price_path = tmp_path / "bhavcopy_prices.parquet"
    _price_frame().to_parquet(price_path, index=False)
    engine = _temp_engine(tmp_path)
    saved_progress: dict = {}

    def interrupt_after_commit(progress: dict) -> None:
        saved_progress.update(progress)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        import_bhavcopy_price_store(
            engine,
            price_path,
            batch_size=1,
            progress=interrupt_after_commit,
        )
    assert saved_progress["next_row"] == 1
    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(PriceBar)) == 1

    result = import_bhavcopy_price_store(
        engine,
        price_path,
        batch_size=1,
        start_row=saved_progress["next_row"],
    )
    assert result["complete"]
    assert result["next_row"] == 2
    assert verify_database_import(engine, price_path)["database_price_rows"] == 2

    # A complete rerun is an idempotent upsert, not a duplicate insert.
    import_bhavcopy_price_store(engine, price_path, batch_size=2)
    assert verify_database_import(engine, price_path)["database_price_rows"] == 2
    engine.dispose()


def test_sec_only_import_creates_quality_flag_and_aggregate_audit(tmp_path: Path) -> None:
    price_path = tmp_path / "sec-only.parquet"
    frame = _price_frame().iloc[:1].copy()
    frame["source"] = "sec_bhavdata"
    frame.to_parquet(price_path, index=False)
    engine = _temp_engine(tmp_path)

    result = import_bhavcopy_price_store(engine, price_path, batch_size=10)

    assert result["quality_flagged"] == 1
    with engine.connect() as connection:
        row = connection.execute(select(PriceBar.ohlc_source_rank, PriceBar.quality_flags)).one()
        assert row.ohlc_source_rank == SEC_BHAVDATA_OHLC_SOURCE_RANK
        assert "PRIMARY_BHAVCOPY_OHLC_MISSING" in row.quality_flags
        assert connection.scalar(select(func.count()).select_from(QualityAudit)) == 1
    engine.dispose()


def test_database_preflight_creates_and_versions_empty_database(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "migrated.sqlite"
    monkeypatch.setenv("INDIA_DATA_DB_PATH", str(db_path))
    engine = build_engine(
        StorageSettings(
            database_url=sqlite_database_url(db_path),
            sqlite_path=db_path,
            raw_payload_root=tmp_path / "raw_payloads",
        )
    )
    verified = ensure_database_schema(engine)
    # Assert against the current Alembic head rather than a literal revision, so
    # adding a migration does not require editing this test.
    _, expected_head = pipeline_module._alembic_configuration(
        database_url=engine.url.render_as_string(hide_password=False)
    )
    assert verified["revision"] == expected_head
    assert verified["journal_mode"] == "wal"
    engine.dispose()


def test_cleanup_refuses_a_broad_repository_root() -> None:
    with pytest.raises(RuntimeError, match="broad cleanup root"):
        pipeline_module._remove_cleanup_candidates(
            [],
            allowed_roots=(pipeline_module.WORKTREE_ROOT,),
        )


def test_one_command_pipeline_verifies_and_resumes_without_repeating_download(
    tmp_path: Path,
    monkeypatch,
) -> None:
    database_path = tmp_path / "pipeline.sqlite"
    raw_dir = tmp_path / "raw"
    store_dir = tmp_path / "store"
    checkpoint_path = tmp_path / "checkpoint.json"
    monkeypatch.delenv("STOCKSTART_DB_URL", raising=False)
    monkeypatch.setenv("INDIA_DATA_DB_PATH", str(database_path))

    download_calls = 0

    def fixture_download(_args):
        nonlocal download_calls
        download_calls += 1
        target = raw_dir / "raw_bhavcopy" / "BhavCopy_NSE_CM_0_0_0_20260807_F_0000.csv.zip"
        target.parent.mkdir(parents=True, exist_ok=True)
        frame = pd.DataFrame(
            {
                "TradDt": ["2026-08-07"],
                "TckrSymb": ["RELIANCE"],
                "SctySrs": ["EQ"],
                "OpnPric": [1400.0],
                "HghPric": [1425.0],
                "LwPric": [1390.0],
                "ClsPric": [1420.0],
                "PrvsClsgPric": [1395.0],
                "TtlTradgVol": [1_000_000],
                "TtlTrfVal": [1_420_000_000.0],
                "ISIN": ["INE002A01018"],
            }
        )
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr(target.name.removesuffix(".zip"), frame.to_csv(index=False))
        return {"fixture": True}

    monkeypatch.setattr(pipeline_module, "run_download", fixture_download)

    cli = [
        "--start",
        "2026-08-07",
        "--end",
        "2026-08-07",
        "--raw-dir",
        str(raw_dir),
        "--store-dir",
        str(store_dir),
        "--checkpoint-path",
        str(checkpoint_path),
        "--skip-sec-bhavdata",
        "--skip-index-close",
        "--no-membership",
        "--import-batch-size",
        "1",
    ]
    remove_candidates = pipeline_module._remove_cleanup_candidates

    def interrupt_cleanup(paths, *, allowed_roots):
        remove_candidates(paths[:1], allowed_roots=allowed_roots)
        raise KeyboardInterrupt

    monkeypatch.setattr(pipeline_module, "_remove_cleanup_candidates", interrupt_cleanup)
    with pytest.raises(KeyboardInterrupt):
        pipeline_module.run_pipeline(pipeline_module.build_arg_parser().parse_args(cli))
    interrupted = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    assert interrupted["stages"]["cleanup"]["status"] == "interrupted"
    assert interrupted["stages"]["cleanup"]["details"]["contract"]

    monkeypatch.setattr(pipeline_module, "_remove_cleanup_candidates", remove_candidates)
    first = pipeline_module.run_pipeline(pipeline_module.build_arg_parser().parse_args(cli))
    assert download_calls == 1
    assert first["stages"]["final_verification"]["status"] == "completed"
    assert first["stages"]["cleanup"]["status"] == "completed"
    assert first["stages"]["cleanup"]["details"]["verification"]["files_removed"] >= 3
    assert not (
        raw_dir / "raw_bhavcopy" / "BhavCopy_NSE_CM_0_0_0_20260807_F_0000.csv.zip"
    ).exists()
    assert not (store_dir / "_parse_manifest.json").exists()
    assert not list(store_dir.joinpath("_shards").glob("shard_*.parquet"))
    assert (store_dir / "bhavcopy_prices.parquet").exists()

    # A repeated identical command verifies the cleanup contract and skips the
    # upstream stages even though their reconstructible inputs were removed.
    second = pipeline_module.run_pipeline(pipeline_module.build_arg_parser().parse_args(cli))
    assert download_calls == 1
    assert second["stages"]["database_import"]["status"] == "completed"

    engine = build_engine(
        StorageSettings(
            database_url=sqlite_database_url(database_path),
            sqlite_path=database_path,
            raw_payload_root=tmp_path / "raw_payloads",
        )
    )
    assert verify_database_import(engine, store_dir / "bhavcopy_prices.parquet")[
        "database_price_rows"
    ] == 1
    engine.dispose()
