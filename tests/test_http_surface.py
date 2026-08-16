"""Pin the HTTP contract that survived the split of api.py into routers.

Route paths, methods, request-body fields, and error status codes are external:
the checked-in UI is a client, and `/docs` is published. Splitting a 441-line
module into an app plus four routers is only safe if none of that moves, so it
is asserted by value here rather than by inspection.

Routes are checked by *request*, not by walking `app.routes` — this FastAPI
version keeps included routers as opaque nodes rather than flattening them, so
introspecting the route list would prove nothing about what is actually served.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from investment_research.interfaces.http.app import app

# path -> the HTTP methods the OpenAPI document must advertise.
EXPECTED_PATHS: dict[str, list[str]] = {
    "/": ["get"],
    "/api/tickers": ["get"],
    "/api/india/screener/meta": ["get"],
    "/api/india/screener": ["get"],
    "/api/india/stocks/{symbol}/history": ["get"],
    "/api/screener/metadata": ["get"],
    "/api/screener": ["get"],
    "/api/screener/{symbol}": ["get"],
    "/api/india/ingestion/status": ["get"],
    "/api/india/ingestion/budget": ["get"],
    "/api/report": ["post"],
    "/api/report/{run_id}/download": ["get"],
}

EXPECTED_REPORT_REQUEST_FIELDS = {
    "tickers",
    "market",
    "horizon",
    "refresh_data",
    "include_macro",
    "sentiment_lookback_days",
    "enable_llm_explanations",
    "model_feature_panel",
    "as_of_date",
    "replay_manifest",
    "enable_label_stability",
    "report_audience",
    "enable_capital_returns",
    "enable_valuation",
    "enable_phase8_analysis",
}


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(app)


def test_openapi_advertises_exactly_the_documented_paths() -> None:
    schema = app.openapi()
    assert {path: sorted(methods) for path, methods in schema["paths"].items()} == {
        path: sorted(methods) for path, methods in EXPECTED_PATHS.items()
    }


def test_report_request_body_fields_are_unchanged() -> None:
    schema = app.openapi()
    properties = schema["components"]["schemas"]["ReportRequest"]["properties"]
    assert set(properties) == EXPECTED_REPORT_REQUEST_FIELDS


def test_documentation_routes_are_served(client: TestClient) -> None:
    for path in ("/docs", "/openapi.json", "/redoc"):
        assert client.get(path).status_code == 200, path


def test_ui_shell_and_ticker_catalog_are_served(client: TestClient) -> None:
    assert client.get("/").status_code == 200
    payload = client.get("/api/tickers").json()
    assert set(payload) == {"market", "tickers", "count"}
    assert payload["market"] == "US"


def test_unknown_market_is_a_client_error(client: TestClient) -> None:
    assert client.get("/api/tickers", params={"market": "NOPE"}).status_code == 400


def test_report_creation_rejects_an_empty_ticker_list(client: TestClient) -> None:
    response = client.post("/api/report", json={"tickers": [], "market": "US"})
    assert response.status_code == 400
    assert "ticker" in response.json()["detail"].lower()


def test_report_creation_rejects_an_oversized_ticker_list(client: TestClient) -> None:
    response = client.post(
        "/api/report", json={"tickers": [f"T{i}" for i in range(26)], "market": "US"}
    )
    assert response.status_code == 400
    assert "25" in response.json()["detail"]


def test_replay_manifest_outside_the_manifest_root_is_not_found(client: TestClient) -> None:
    """Path traversal must not escape the manifest directory."""

    response = client.post(
        "/api/report",
        json={"tickers": ["AAPL"], "market": "US", "replay_manifest": "../../etc/passwd"},
    )
    assert response.status_code == 404


def test_missing_report_download_is_not_found(client: TestClient) -> None:
    assert client.get("/api/report/no-such-run/download").status_code == 404


def test_screener_rate_limit_constants_are_unchanged() -> None:
    from investment_research.interfaces.http import deps

    assert deps.SCREENER_RATE_LIMIT == 120
    assert deps.SCREENER_RATE_WINDOW_SECONDS == 60


def test_legacy_api_module_serves_the_same_application() -> None:
    """`uvicorn investment_research.api:app` is documented and must still work."""

    from investment_research import api

    assert api.app is app
