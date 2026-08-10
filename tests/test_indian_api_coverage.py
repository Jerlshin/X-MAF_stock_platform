"""Measure IndianAPI data coverage for a configurable sample of Indian stocks.

The live test is intentionally opt-in because every request can consume an API
credit.  IndianAPI's official documentation is available at:
https://indianapi.in/documentation/indian-stock-market

Example:
    RUN_INDIAN_API_LIVE_TEST=1 \
      INDIAN_API_TEST_STOCKS=RELIANCE,TCS,INFY \
      python -m unittest tests.test_indian_api_coverage -v

Environment variables:
    INDIAN_API_KEY              Required API key (normally loaded from .env).
    INDIAN_API_BASE_URL         Plan-specific origin. Defaults to the Free/Hobby
                                origin: https://stock.indianapi.in.
    INDIAN_API_TEST_STOCKS      Comma-separated company names or NSE symbols.
    INDIAN_API_TEST_ENDPOINTS   Any of stock, historical_data,
                                historical_stats, recent_announcements.
    INDIAN_API_REPORT_PATH      JSON report path. Defaults under runtime/reports.
    INDIAN_API_STORE_RAW_RESPONSES
                                Set to 1 to preserve complete response payloads.
    INDIAN_API_RAW_REPORT_PATH  Full-response JSON path. Defaults under
                                runtime/reports.
    INDIAN_API_TIMEOUT_SECONDS  Per-request timeout; defaults to 30 seconds.
"""

from __future__ import annotations

import json
import os
import time
import unittest
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import requests
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_REPORT_ROOT = PROJECT_ROOT / "runtime" / "reports"
OFFICIAL_FREE_BASE_URL = "https://stock.indianapi.in"
DEFAULT_STOCKS = ("RELIANCE", "TCS", "INFY")
DEFAULT_ENDPOINTS = (
    "stock",
    "historical_data",
    "historical_stats",
    "recent_announcements",
)
RUN_LIVE = os.getenv("RUN_INDIAN_API_LIVE_TEST", "").strip().lower() in {
    "1",
    "true",
    "yes",
}


@dataclass(frozen=True)
class EndpointSpec:
    path: str
    stock_parameter: str
    fixed_parameters: dict[str, str]


ENDPOINT_SPECS = {
    "stock": EndpointSpec("/stock", "name", {}),
    "historical_data": EndpointSpec(
        "/historical_data",
        "stock_name",
        {"period": "1m", "filter": "default"},
    ),
    "historical_stats": EndpointSpec(
        "/historical_stats",
        "stock_name",
        {"stats": "all"},
    ),
    "recent_announcements": EndpointSpec(
        "/recent_announcements",
        "stock_name",
        {},
    ),
}


def _csv_values(raw_value: str | None, defaults: Iterable[str]) -> tuple[str, ...]:
    values = [value.strip() for value in (raw_value or "").split(",") if value.strip()]
    return tuple(dict.fromkeys(values or defaults))


def _safe_float(raw_value: str | None, default: float) -> float:
    try:
        return max(1.0, float(raw_value or default))
    except (TypeError, ValueError):
        return default


def _enabled(raw_value: str | None) -> bool:
    return (raw_value or "").strip().lower() in {"1", "true", "yes"}


def _node_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return type(value).__name__


def summarize_json_payload(payload: Any) -> dict[str, Any]:
    """Return shape/volume metrics without copying the complete API payload."""

    node_counts: defaultdict[str, int] = defaultdict(int)
    leaf_path_counts: defaultdict[str, int] = defaultdict(int)
    list_lengths: defaultdict[str, list[int]] = defaultdict(list)
    iso_dates: defaultdict[str, list[str]] = defaultdict(list)
    max_depth = 0

    def visit(value: Any, path: str, depth: int) -> None:
        nonlocal max_depth
        max_depth = max(max_depth, depth)
        kind = _node_type(value)
        node_counts[kind] += 1

        if isinstance(value, dict):
            if not value:
                leaf_path_counts[path or "$"] += 1
            for key, child in value.items():
                child_path = f"{path}.{key}" if path else str(key)
                visit(child, child_path, depth + 1)
            return

        if isinstance(value, list):
            list_lengths[path or "$"].append(len(value))
            if not value:
                leaf_path_counts[f"{path or '$'}[]"] += 1
            for child in value:
                visit(child, f"{path or '$'}[]", depth + 1)
            return

        leaf_path = path or "$"
        leaf_path_counts[leaf_path] += 1
        if isinstance(value, str) and len(value) >= 10:
            candidate = value[:10]
            try:
                date.fromisoformat(candidate)
            except ValueError:
                pass
            else:
                iso_dates[leaf_path].append(candidate)

    visit(payload, "", 0)
    top_level: dict[str, dict[str, Any]] = {}
    if isinstance(payload, dict):
        for key, value in payload.items():
            item: dict[str, Any] = {"type": _node_type(value)}
            if isinstance(value, (dict, list, str)):
                item["size"] = len(value)
            item["non_null"] = value is not None
            top_level[str(key)] = item
    elif isinstance(payload, list):
        top_level["$"] = {"type": "array", "size": len(payload), "non_null": True}

    normalized_list_lengths = {
        path: {
            "occurrences": len(lengths),
            "total_items": sum(lengths),
            "min_items": min(lengths),
            "max_items": max(lengths),
        }
        for path, lengths in sorted(list_lengths.items())
    }
    scalar_values = sum(
        node_counts[kind] for kind in ("boolean", "number", "string", "null")
    )
    serialized_bytes = len(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    return {
        "root_type": _node_type(payload),
        "serialized_json_bytes": serialized_bytes,
        "max_depth": max_depth,
        "node_counts": dict(sorted(node_counts.items())),
        "scalar_values": scalar_values,
        "null_values": node_counts["null"],
        "top_level_field_count": len(payload) if isinstance(payload, dict) else 0,
        "top_level_fields": top_level,
        "unique_leaf_path_count": len(leaf_path_counts),
        "leaf_path_counts": dict(sorted(leaf_path_counts.items())),
        "list_lengths": normalized_list_lengths,
        "iso_date_ranges": {
            path: {"count": len(values), "first": min(values), "last": max(values)}
            for path, values in sorted(iso_dates.items())
        },
    }


def _quota_headers(response: requests.Response) -> dict[str, str]:
    return {
        key: value
        for key, value in response.headers.items()
        if any(token in key.lower() for token in ("ratelimit", "rate-limit", "quota", "credit"))
    }


class IndianAPIClient:
    """Minimal read-only client that never logs or serializes the API key."""

    def __init__(
        self,
        api_key: str,
        base_url: str = OFFICIAL_FREE_BASE_URL,
        timeout_seconds: float = 30.0,
        session: requests.Session | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("INDIAN_API_KEY is required")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.session = session or requests.Session()
        self.session.headers.update({"X-API-Key": api_key.strip(), "Accept": "application/json"})

    def get(
        self,
        endpoint: str,
        parameters: dict[str, str] | None = None,
        retain_values: bool = False,
    ) -> dict[str, Any]:
        started = time.monotonic()
        try:
            response = self.session.get(
                f"{self.base_url}/{endpoint.lstrip('/')}",
                params=parameters or {},
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as exc:
            return {
                "success": False,
                "status_code": None,
                "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
                "error": f"{type(exc).__name__}: {exc}",
            }

        result: dict[str, Any] = {
            "success": response.ok,
            "status_code": response.status_code,
            "elapsed_ms": round(response.elapsed.total_seconds() * 1000, 1),
            "response_bytes": len(response.content),
            "content_type": response.headers.get("Content-Type", ""),
            "quota_headers": _quota_headers(response),
        }
        try:
            payload = response.json()
        except ValueError:
            result["error"] = response.text[:300]
            return result

        if response.ok:
            result["payload"] = summarize_json_payload(payload)
            if retain_values:
                result["values"] = payload
        else:
            result["error_payload"] = payload
        return result


def build_coverage_report(
    client: IndianAPIClient,
    stocks: Iterable[str],
    endpoint_names: Iterable[str],
    retain_values: bool = False,
) -> dict[str, Any]:
    selected_stocks = tuple(stocks)
    selected_endpoints = tuple(endpoint_names)
    unknown = [name for name in selected_endpoints if name not in ENDPOINT_SPECS]
    if unknown:
        raise ValueError(
            f"Unknown INDIAN_API_TEST_ENDPOINTS values: {', '.join(unknown)}. "
            f"Choose from {', '.join(ENDPOINT_SPECS)}."
        )

    stock_reports: dict[str, Any] = {}
    all_leaf_paths: set[str] = set()
    total_bytes = 0
    total_scalars = 0
    successful_calls = 0
    attempted_calls = 0

    endpoint_success_counts = {name: 0 for name in selected_endpoints}
    endpoint_status_codes: dict[str, defaultdict[str, int]] = {
        name: defaultdict(int) for name in selected_endpoints
    }

    for stock in selected_stocks:
        endpoint_reports: dict[str, Any] = {}
        for endpoint_name in selected_endpoints:
            spec = ENDPOINT_SPECS[endpoint_name]
            parameters = {spec.stock_parameter: stock, **spec.fixed_parameters}
            endpoint_report = client.get(
                spec.path,
                parameters,
                retain_values=retain_values,
            )
            endpoint_reports[endpoint_name] = endpoint_report
            attempted_calls += 1
            endpoint_status_codes[endpoint_name][str(endpoint_report["status_code"])] += 1
            if endpoint_report["success"]:
                successful_calls += 1
                endpoint_success_counts[endpoint_name] += 1
                total_bytes += endpoint_report["response_bytes"]
                payload_summary = endpoint_report["payload"]
                total_scalars += payload_summary["scalar_values"]
                all_leaf_paths.update(payload_summary["leaf_path_counts"])

        successful = [name for name, report in endpoint_reports.items() if report["success"]]
        stock_reports[stock] = {
            "successful_endpoint_count": len(successful),
            "successful_endpoints": successful,
            "endpoints": endpoint_reports,
        }

    usage = client.get("/usage", retain_values=retain_values)
    return {
        "base_url": client.base_url,
        "stocks": list(selected_stocks),
        "endpoint_names": list(selected_endpoints),
        "aggregate": {
            "attempted_calls": attempted_calls,
            "successful_calls": successful_calls,
            "success_rate_percent": round(100 * successful_calls / max(1, attempted_calls), 1),
            "successful_response_bytes": total_bytes,
            "scalar_values_observed": total_scalars,
            "unique_leaf_paths_observed": len(all_leaf_paths),
            "endpoint_success_counts": endpoint_success_counts,
            "endpoint_status_codes": {
                name: dict(sorted(counts.items()))
                for name, counts in endpoint_status_codes.items()
            },
        },
        "api_usage": usage,
        "stock_reports": stock_reports,
    }


def _report_path() -> Path:
    configured = os.getenv("INDIAN_API_REPORT_PATH", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return RUNTIME_REPORT_ROOT / "indian_api_coverage.json"


def _raw_report_path() -> Path:
    configured = os.getenv("INDIAN_API_RAW_REPORT_PATH", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return RUNTIME_REPORT_ROOT / "indian_api_full_responses.json"


def build_raw_response_document(report: dict[str, Any]) -> dict[str, Any]:
    """Build a reviewable document containing the complete retained payloads."""

    stock_data: dict[str, Any] = {}
    for stock, stock_report in report["stock_reports"].items():
        endpoint_data: dict[str, Any] = {}
        for endpoint_name, endpoint_report in stock_report["endpoints"].items():
            spec = ENDPOINT_SPECS[endpoint_name]
            request_parameters = {
                spec.stock_parameter: stock,
                **spec.fixed_parameters,
            }
            stored_response: dict[str, Any] = {
                "request": {
                    "method": "GET",
                    "path": spec.path,
                    "parameters": request_parameters,
                },
                "status_code": endpoint_report.get("status_code"),
                "success": endpoint_report.get("success", False),
                "data": endpoint_report.get("values"),
            }
            if "error_payload" in endpoint_report:
                stored_response["error_payload"] = endpoint_report["error_payload"]
            if "error" in endpoint_report:
                stored_response["error"] = endpoint_report["error"]
            endpoint_data[endpoint_name] = stored_response
        stock_data[stock] = endpoint_data

    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source": {
            "provider": "IndianAPI",
            "base_url": report["base_url"],
            "documentation": "https://indianapi.in/documentation/indian-stock-market",
        },
        "stocks": report["stocks"],
        "endpoints": report["endpoint_names"],
        "data": stock_data,
    }


def discard_retained_values(report: dict[str, Any]) -> None:
    """Keep the regular coverage report compact after the raw document is saved."""

    for stock_report in report["stock_reports"].values():
        for endpoint_report in stock_report["endpoints"].values():
            endpoint_report.pop("values", None)
    report["api_usage"].pop("values", None)


class IndianAPIPayloadSummaryTests(unittest.TestCase):
    def test_summary_counts_nested_shape_without_retaining_values(self) -> None:
        payload = {
            "price": 10.5,
            "as_of": "2026-08-06",
            "news": [{"title": "Example"}, {"title": None}],
        }

        summary = summarize_json_payload(payload)

        self.assertEqual(summary["root_type"], "object")
        self.assertEqual(summary["top_level_field_count"], 3)
        self.assertEqual(summary["leaf_path_counts"]["news[].title"], 2)
        self.assertEqual(summary["list_lengths"]["news"]["total_items"], 2)
        self.assertEqual(summary["iso_date_ranges"]["as_of"]["first"], "2026-08-06")
        self.assertEqual(summary["scalar_values"], 4)
        self.assertNotIn("Example", json.dumps(summary))

    def test_raw_document_keeps_values_separate_from_coverage_report(self) -> None:
        report = {
            "base_url": OFFICIAL_FREE_BASE_URL,
            "stocks": ["ITC"],
            "endpoint_names": ["stock"],
            "api_usage": {"values": {"remaining_requests": 5}},
            "stock_reports": {
                "ITC": {
                    "endpoints": {
                        "stock": {
                            "status_code": 200,
                            "success": True,
                            "values": {"companyName": "ITC Limited"},
                        }
                    }
                }
            },
        }

        raw_document = build_raw_response_document(report)
        discard_retained_values(report)

        self.assertEqual(raw_document["data"]["ITC"]["stock"]["data"]["companyName"], "ITC Limited")
        self.assertNotIn("values", report["stock_reports"]["ITC"]["endpoints"]["stock"])
        self.assertNotIn("values", report["api_usage"])


@unittest.skipUnless(RUN_LIVE, "set RUN_INDIAN_API_LIVE_TEST=1 to authorize live API calls")
class IndianAPILiveCoverageTests(unittest.TestCase):
    def test_specific_stock_data_coverage(self) -> None:
        load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=False)
        api_key = os.getenv("INDIAN_API_KEY", "").strip()
        self.assertTrue(api_key, "INDIAN_API_KEY is missing from the process or project .env")

        stocks = _csv_values(os.getenv("INDIAN_API_TEST_STOCKS"), DEFAULT_STOCKS)
        endpoint_names = _csv_values(os.getenv("INDIAN_API_TEST_ENDPOINTS"), DEFAULT_ENDPOINTS)
        store_raw_responses = _enabled(os.getenv("INDIAN_API_STORE_RAW_RESPONSES"))
        client = IndianAPIClient(
            api_key=api_key,
            base_url=os.getenv("INDIAN_API_BASE_URL", OFFICIAL_FREE_BASE_URL),
            timeout_seconds=_safe_float(os.getenv("INDIAN_API_TIMEOUT_SECONDS"), 30.0),
        )
        report = build_coverage_report(
            client,
            stocks,
            endpoint_names,
            retain_values=store_raw_responses,
        )

        raw_report_path: Path | None = None
        if store_raw_responses:
            raw_report_path = _raw_report_path()
            raw_report_path.parent.mkdir(parents=True, exist_ok=True)
            raw_report_path.write_text(
                json.dumps(build_raw_response_document(report), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            discard_retained_values(report)

        report_path = _report_path()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

        concise = {
            "report_path": str(report_path),
            "raw_report_path": str(raw_report_path) if raw_report_path else None,
            "aggregate": report["aggregate"],
            "per_stock": {
                stock: details["successful_endpoints"]
                for stock, details in report["stock_reports"].items()
            },
            "usage_status": report["api_usage"].get("status_code"),
        }
        print("\nINDIAN_API_COVERAGE=" + json.dumps(concise, sort_keys=True))

        stock_failures = {
            stock: details["endpoints"]["stock"]
            for stock, details in report["stock_reports"].items()
            if "stock" in details["endpoints"] and not details["endpoints"]["stock"]["success"]
        }
        self.assertFalse(
            stock_failures,
            "The core /stock request failed. Check the report and ensure INDIAN_API_BASE_URL "
            "matches the API plan (stock/dev/analyst/pro).",
        )


if __name__ == "__main__":
    unittest.main()
