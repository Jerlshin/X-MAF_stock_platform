from __future__ import annotations

import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from scripts import export_indian_api_ohlc
from scripts.export_indian_api_ohlc import (
    OHLCUnavailableError,
    extract_ohlc_rows,
    fetch_historical_payload,
    keep_last_six_months,
    write_ohlc_csv,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAVED_RELIANCE_RESPONSE = (
    PROJECT_ROOT / "runtime" / "reports" / "reliance_6m_historical_response.json"
)


def test_extracts_metric_series_and_writes_csv() -> None:
    payload = {
        "datasets": [
            {"metric": "Open", "values": [["2026-08-06", 100], ["2026-08-07", 102]]},
            {"metric": "High", "values": [["2026-08-06", 105], ["2026-08-07", 106]]},
            {"metric": "Low", "values": [["2026-08-06", 98], ["2026-08-07", 101]]},
            {"metric": "Close", "values": [["2026-08-06", 103], ["2026-08-07", 104]]},
            {"metric": "Volume", "values": [["2026-08-06", 1000], ["2026-08-07", 1200]]},
        ]
    }

    rows = extract_ohlc_rows(payload)

    assert rows[0] == {
        "date": "2026-08-06",
        "open": 100,
        "high": 105,
        "low": 98,
        "close": 103,
        "volume": 1000,
    }
    with TemporaryDirectory() as directory:
        output = Path(directory) / "reliance.csv"
        assert write_ohlc_csv(rows, output) == 2
        with output.open(encoding="utf-8", newline="") as handle:
            written = list(csv.DictReader(handle))
        assert written[1]["close"] == "104"
        assert list(written[0]) == ["date", "open", "high", "low", "close", "volume"]


def test_extracts_list_of_ohlc_records() -> None:
    payload = {
        "data": [
            {
                "timestamp": "2026-08-07T15:30:00",
                "open_price": "100.5",
                "high_price": "104",
                "low_price": "99",
                "close_price": "102.25",
                "total_volume": "1,250",
            }
        ]
    }

    assert extract_ohlc_rows(payload) == [
        {
            "date": "2026-08-07",
            "open": 100.5,
            "high": 104,
            "low": 99,
            "close": 102.25,
            "volume": 1250,
        }
    ]


def test_rejects_documented_price_only_history() -> None:
    payload = {
        "datasets": [
            {"metric": "Price", "values": [["2026-08-07", "1390.50"]]},
            {"metric": "DMA50", "values": [["2026-08-07", "1410.25"]]},
            {"metric": "Volume", "values": [["2026-08-07", 2000000]]},
        ]
    }

    with pytest.raises(OHLCUnavailableError, match="Missing series: open, high, low, close"):
        extract_ohlc_rows(payload)


def test_saved_reliance_response_is_price_history_not_ohlc() -> None:
    """Validate the exact JSON saved by the live RELIANCE capability probe."""

    if not SAVED_RELIANCE_RESPONSE.exists():
        pytest.skip("Run scripts/export_indian_api_ohlc.py to capture the live response.")

    payload = json.loads(SAVED_RELIANCE_RESPONSE.read_text(encoding="utf-8"))
    datasets = payload.get("datasets", [])
    metrics = {dataset.get("metric") for dataset in datasets}

    assert {"Price", "Volume"}.issubset(metrics)
    assert metrics.isdisjoint({"Open", "High", "Low", "Close"})
    with pytest.raises(OHLCUnavailableError, match="Missing series: open, high, low, close"):
        extract_ohlc_rows(payload)


def test_keeps_only_latest_six_calendar_months() -> None:
    rows = [
        {"date": "2026-01-31"},
        {"date": "2026-02-07"},
        {"date": "2026-08-07"},
    ]

    assert keep_last_six_months(rows) == rows[1:]


def test_fetches_six_month_history_in_one_request(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    expected_payload = {"datasets": []}

    class FakeResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, list[object]]:
            return expected_payload

    def fake_get(url: str, **kwargs: object) -> FakeResponse:
        calls.append((url, kwargs))
        return FakeResponse()

    monkeypatch.setattr(export_indian_api_ohlc.requests, "get", fake_get)

    assert fetch_historical_payload(
        api_key="test-key",
        base_url="https://dev.indianapi.in/",
        stock="RELIANCE",
        period="6m",
        timeout_seconds=30,
    ) == expected_payload
    assert calls == [
        (
            "https://dev.indianapi.in/historical_data",
            {
                "headers": {"X-API-Key": "test-key", "Accept": "application/json"},
                "params": {
                    "stock_name": "RELIANCE",
                    "period": "6m",
                    "filter": "price",
                },
                "timeout": 30,
            },
        )
    ]
