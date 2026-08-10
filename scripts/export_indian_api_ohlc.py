"""Test whether IndianAPI can export genuine historical OHLC data to CSV.

The documented ``/historical_data`` response normally contains a single Price
series rather than Open/High/Low/Close candles.  This exporter deliberately
refuses to manufacture OHLC rows from one price.  It writes a CSV only when the
API response actually contains all four values for every retained date.

Example:
    python scripts/export_indian_api_ohlc.py \
      --stock RELIANCE \
      --period 6m \
      --output runtime/reports/reliance_6m_ohlc.csv
"""

from __future__ import annotations

import argparse
import calendar
import csv
import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Iterable

import requests
from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE_URL = "https://dev.indianapi.in"
DEFAULT_OUTPUT = PROJECT_ROOT / "runtime" / "reports" / "reliance_6m_ohlc.csv"
DEFAULT_RESPONSE_JSON = (
    PROJECT_ROOT / "runtime" / "reports" / "reliance_6m_historical_response.json"
)
CSV_COLUMNS = ("date", "open", "high", "low", "close", "volume")
OHLC_FIELDS = ("open", "high", "low", "close")


class OHLCUnavailableError(ValueError):
    """Raised when a response does not contain genuine OHLC observations."""


def _normalized_name(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _metric_name(value: Any) -> str | None:
    normalized = _normalized_name(value)
    aliases = {
        "open": ("open", "openprice", "openingprice"),
        "high": ("high", "highprice"),
        "low": ("low", "lowprice"),
        "close": ("close", "closeprice", "closingprice"),
        "volume": ("volume", "tradedvolume", "totalvolume"),
    }
    for canonical, names in aliases.items():
        if normalized in names or any(normalized.startswith(name) for name in names):
            return canonical
    return None


def _number(value: Any, *, field: str, row_date: str) -> float | int:
    if isinstance(value, bool) or value is None:
        raise OHLCUnavailableError(f"Missing numeric {field!r} value for {row_date}.")
    if isinstance(value, (int, float)):
        return value
    cleaned = str(value).strip().replace(",", "")
    try:
        parsed = float(cleaned)
    except ValueError as exc:
        raise OHLCUnavailableError(
            f"Invalid numeric {field!r} value for {row_date}: {value!r}."
        ) from exc
    return int(parsed) if parsed.is_integer() else parsed


def _date_text(value: Any) -> str:
    candidate = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(candidate).isoformat()
    except ValueError as exc:
        raise OHLCUnavailableError(f"Invalid or missing OHLC date: {value!r}.") from exc


def _validate_row(row: dict[str, Any]) -> dict[str, Any]:
    row_date = _date_text(row.get("date"))
    normalized = {"date": row_date}
    for field in OHLC_FIELDS:
        normalized[field] = _number(row.get(field), field=field, row_date=row_date)
    normalized["volume"] = (
        ""
        if row.get("volume") in (None, "")
        else _number(row["volume"], field="volume", row_date=row_date)
    )
    if normalized["high"] < normalized["low"]:
        raise OHLCUnavailableError(f"High is below low for {row_date}.")
    if normalized["high"] < max(normalized["open"], normalized["close"]):
        raise OHLCUnavailableError(f"High is below open or close for {row_date}.")
    if normalized["low"] > min(normalized["open"], normalized["close"]):
        raise OHLCUnavailableError(f"Low is above open or close for {row_date}.")
    return normalized


def _record_candidates(payload: Any) -> Iterable[list[dict[str, Any]]]:
    if isinstance(payload, list):
        if payload and all(isinstance(item, dict) for item in payload):
            yield payload
        for item in payload:
            yield from _record_candidates(item)
    elif isinstance(payload, dict):
        for value in payload.values():
            yield from _record_candidates(value)


def _rows_from_record_objects(payload: Any) -> list[dict[str, Any]]:
    candidates: list[list[dict[str, Any]]] = []
    for records in _record_candidates(payload):
        parsed: list[dict[str, Any]] = []
        for record in records:
            key_map = {_normalized_name(key): key for key in record}
            date_key = next(
                (key_map[name] for name in ("date", "datetime", "timestamp") if name in key_map),
                None,
            )
            field_keys = {
                field: next(
                    (original for normalized, original in key_map.items() if _metric_name(normalized) == field),
                    None,
                )
                for field in (*OHLC_FIELDS, "volume")
            }
            if not date_key or any(field_keys[field] is None for field in OHLC_FIELDS):
                parsed = []
                break
            row = {"date": record[date_key]}
            for field, original_key in field_keys.items():
                row[field] = record.get(original_key) if original_key else None
            parsed.append(_validate_row(row))
        if parsed:
            candidates.append(parsed)
    return max(candidates, key=len) if candidates else []


def _rows_from_metric_datasets(payload: Any) -> list[dict[str, Any]]:
    datasets = payload.get("datasets") if isinstance(payload, dict) else None
    if not isinstance(datasets, list):
        return []

    series: dict[str, dict[str, Any]] = {}
    reported_metrics: list[str] = []
    for dataset in datasets:
        if not isinstance(dataset, dict):
            continue
        reported_name = dataset.get("metric") or dataset.get("label")
        reported_metrics.append(str(reported_name or "unknown"))
        metric = _metric_name(reported_name)
        values = dataset.get("values")
        if not metric or not isinstance(values, list):
            continue
        metric_values: dict[str, Any] = {}
        for observation in values:
            if isinstance(observation, (list, tuple)) and len(observation) >= 2:
                metric_values[_date_text(observation[0])] = observation[1]
        if metric_values:
            series[metric] = metric_values

    missing = [field for field in OHLC_FIELDS if field not in series]
    if missing:
        available = ", ".join(reported_metrics) or "none"
        raise OHLCUnavailableError(
            "IndianAPI did not return historical OHLC candles. "
            f"Missing series: {', '.join(missing)}; returned metrics: {available}."
        )

    common_dates = set.intersection(*(set(series[field]) for field in OHLC_FIELDS))
    rows = []
    for row_date in sorted(common_dates):
        row = {"date": row_date}
        for field in OHLC_FIELDS:
            row[field] = series[field][row_date]
        row["volume"] = series.get("volume", {}).get(row_date)
        rows.append(_validate_row(row))
    return rows


def extract_ohlc_rows(payload: Any) -> list[dict[str, Any]]:
    """Normalize genuine OHLC records from supported response shapes."""

    rows = _rows_from_record_objects(payload)
    if not rows:
        rows = _rows_from_metric_datasets(payload)
    if not rows:
        raise OHLCUnavailableError("IndianAPI returned no historical OHLC observations.")
    return sorted(rows, key=lambda row: row["date"])


def _subtract_months(value: date, months: int) -> date:
    absolute_month = value.year * 12 + value.month - 1 - months
    year, zero_based_month = divmod(absolute_month, 12)
    month = zero_based_month + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def keep_last_six_months(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    selected = list(rows)
    if not selected:
        return []
    latest = max(date.fromisoformat(row["date"]) for row in selected)
    cutoff = _subtract_months(latest, 6)
    return [row for row in selected if date.fromisoformat(row["date"]) >= cutoff]


def write_ohlc_csv(rows: Iterable[dict[str, Any]], output_path: Path) -> int:
    selected = list(rows)
    if not selected:
        raise OHLCUnavailableError("No OHLC rows are available to write.")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(selected)
    return len(selected)


def fetch_historical_payload(
    *,
    api_key: str,
    base_url: str,
    stock: str,
    period: str,
    timeout_seconds: float,
) -> Any:
    response = requests.get(
        f"{base_url.rstrip('/')}/historical_data",
        headers={"X-API-Key": api_key, "Accept": "application/json"},
        params={"stock_name": stock, "period": period, "filter": "price"},
        timeout=timeout_seconds,
    )
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        raise RuntimeError(
            f"IndianAPI returned HTTP {response.status_code}: {response.text[:300]}"
        ) from exc
    try:
        return response.json()
    except ValueError as exc:
        raise RuntimeError("IndianAPI returned a non-JSON response.") from exc


def _api_key(env_file: Path) -> str:
    if os.getenv("INDIAN_API_KEY", "").strip():
        return os.environ["INDIAN_API_KEY"].strip()
    load_dotenv(dotenv_path=env_file, override=False)
    key = os.getenv("INDIAN_API_KEY", "").strip()
    if not key:
        raise RuntimeError("INDIAN_API_KEY is missing from the environment or env file.")
    return key


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock", default="RELIANCE")
    parser.add_argument("--period", default="6m", choices=("6m",))
    parser.add_argument(
        "--base-url",
        default=os.getenv("INDIAN_API_BASE_URL", DEFAULT_BASE_URL),
        help="Use https://dev.indianapi.in for the Developer plan.",
    )
    parser.add_argument("--env-file", type=Path, default=PROJECT_ROOT / ".env")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--response-json", type=Path, default=DEFAULT_RESPONSE_JSON)
    parser.add_argument(
        "--payload-json",
        type=Path,
        help="Parse an existing response JSON instead of making a live API request.",
    )
    parser.add_argument("--timeout-seconds", type=float, default=30.0)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.payload_json:
        payload = json.loads(args.payload_json.read_text(encoding="utf-8"))
    else:
        payload = fetch_historical_payload(
            api_key=_api_key(args.env_file),
            base_url=args.base_url,
            stock=args.stock,
            period=args.period,
            timeout_seconds=args.timeout_seconds,
        )
        args.response_json.parent.mkdir(parents=True, exist_ok=True)
        args.response_json.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    try:
        rows = keep_last_six_months(extract_ohlc_rows(payload))
    except OHLCUnavailableError as exc:
        print(f"No CSV written: {exc}", file=sys.stderr)
        if not args.payload_json:
            print(
                f"Raw IndianAPI response saved to {args.response_json.resolve()}",
                file=sys.stderr,
            )
        return 2

    count = write_ohlc_csv(rows, args.output)
    print(
        f"Wrote {count} genuine OHLC rows for {args.stock} "
        f"({rows[0]['date']} to {rows[-1]['date']}) to {args.output.resolve()}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
