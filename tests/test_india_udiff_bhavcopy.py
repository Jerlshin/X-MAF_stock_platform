from __future__ import annotations

import zipfile
from datetime import date
from pathlib import Path

import pandas as pd

from investment_research.data.fundamental.build_india_price_store import _read_old_zip
from investment_research.data.fundamental.download_india_nse_data import (
    UDIFF_BHAVCOPY_START,
    bhavcopy_filename,
    bhavcopy_urls,
)
from investment_research.data.fundamental.prepare_india_bhavcopy_stores import (
    _normalize_bhavcopy_frame,
)


def _udiff_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "TradDt": ["2024-07-08", "2024-07-08"],
            "TckrSymb": ["RELIANCE", "NOT-EQUITY"],
            "SctySrs": ["EQ", "BE"],
            "OpnPric": [3180.0, 10.0],
            "HghPric": [3210.0, 11.0],
            "LwPric": [3170.0, 9.0],
            "ClsPric": [3200.0, 10.5],
            "PrvsClsgPric": [3175.0, 10.0],
            "TtlTradgVol": [1_250_000, 10],
            "TtlTrfVal": [4_000_000_000.0, 100.0],
            "ISIN": ["INE002A01018", "INE000000000"],
        },
        index=[11, 27],
    )


def test_udiff_url_routing_starts_on_official_cutover() -> None:
    legacy_day = date(2024, 7, 5)
    assert UDIFF_BHAVCOPY_START == date(2024, 7, 8)
    assert bhavcopy_filename(legacy_day) == "cm05JUL2024bhav.csv.zip"
    assert "content/historical/EQUITIES" in bhavcopy_urls(legacy_day)[0]

    filename = "BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip"
    assert bhavcopy_filename(UDIFF_BHAVCOPY_START) == filename
    assert bhavcopy_urls(UDIFF_BHAVCOPY_START) == (
        f"https://nsearchives.nseindia.com/content/cm/{filename}",
    )


def test_udiff_frame_normalizes_to_true_ohlcv_contract() -> None:
    normalized = _normalize_bhavcopy_frame(_udiff_frame(), "udiff.csv")

    assert normalized["symbol"].tolist() == ["RELIANCE"]
    row = normalized.iloc[0]
    assert row["date"].date().isoformat() == "2024-07-08"
    assert row["open"] == 3180.0
    assert row["high"] == 3210.0
    assert row["low"] == 3170.0
    assert row["close"] == 3200.0
    assert row["previous_close"] == 3175.0
    assert row["volume"] == 1_250_000
    assert row["turnover"] == 4_000_000_000.0


def test_staged_price_builder_reads_udiff_zip(tmp_path: Path) -> None:
    csv_path = tmp_path / "udiff.csv"
    _udiff_frame().iloc[:1].to_csv(csv_path, index=False)
    zip_path = tmp_path / "BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.write(csv_path, arcname="BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv")

    parsed = _read_old_zip(zip_path)

    assert parsed is not None
    assert parsed["symbol"].tolist() == ["RELIANCE"]
    assert parsed.iloc[0]["source"] == "nse_udiff_bhavcopy"
    assert parsed.iloc[0]["prev_close"] == 3175.0
