"""IndianAPI transport behaviour.

P3's exit criteria require coverage of 200/null/empty/401/422/429/5xx/timeout.
Every test drives a stub transport, so the suite never touches the network and
never needs a key.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from investment_research.platform.settings.india_provider import IndiaDataSettings
from investment_research.platform.settings.storage import StorageSettings, sqlite_database_url
from investment_research.contracts.coverage import (
    AuthenticationError,
    BudgetExhaustedError,
    ItemStatus,
    ProviderDisabledError,
    ProviderError,
    ProviderResult,
    RateLimitedError,
)
from investment_research.data.acquisition.india.indianapi_client import (
    IndianApiClient,
    RequestBudget,
    redact_headers,
    request_hash,
)


class _Response:
    def __init__(self, status_code: int, payload=None, *, headers=None, bad_json: bool = False):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self._bad_json = bad_json

    def json(self):
        if self._bad_json:
            raise ValueError("not json")
        return self._payload


class _Transport:
    """Replays a queued script and records the calls it received."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        item = self._responses.pop(0) if self._responses else _Response(200, {})
        if isinstance(item, Exception):
            raise item
        return item


def _settings(**overrides) -> IndiaDataSettings:
    base = {
        "indian_api_enabled": True,
        "indian_api_base_url": "https://dev.indianapi.in",
        "indian_api_key": "test-key-do-not-log",
        "daily_request_budget": 0,
        "timeout_seconds": 1.0,
    }
    base.update(overrides)
    return IndiaDataSettings(**base)


def _storage(tmp: Path) -> StorageSettings:
    return StorageSettings(
        database_url=sqlite_database_url(tmp / "t.sqlite"),
        sqlite_path=tmp / "t.sqlite",
        raw_payload_root=tmp / "raw",
    )


class ClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _client(self, transport, **kwargs) -> IndianApiClient:
        return IndianApiClient(
            _settings(**kwargs.pop("settings", {})),
            storage=_storage(self.tmp),
            transport=transport,
            sleep=lambda _seconds: None,
            jitter=lambda: 0.5,
            **kwargs,
        )

    def test_successful_call_persists_raw_payload_and_charges_budget(self) -> None:
        transport = _Transport(_Response(200, {"ok": True}))
        client = self._client(transport)

        response = client.request("stock", params={"name": "Reliance"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.payload, {"ok": True})
        self.assertEqual(client.budget.used, 1)
        self.assertIsNotNone(response.raw_path)
        self.assertTrue(response.raw_path.exists())
        self.assertEqual(json.loads(response.raw_path.read_text()), {"ok": True})

    def test_api_key_is_sent_but_never_reaches_hashes_or_logs(self) -> None:
        transport = _Transport(_Response(200, {"ok": True}))
        client = self._client(transport)
        response = client.request("stock", params={"name": "Reliance"})

        self.assertEqual(transport.calls[0]["headers"]["X-API-Key"], "test-key-do-not-log")
        self.assertNotIn("test-key-do-not-log", response.request_hash)
        redacted = redact_headers(transport.calls[0]["headers"])
        self.assertEqual(redacted["X-API-Key"], "***REDACTED***")
        self.assertNotIn("test-key-do-not-log", json.dumps(redacted))

    def test_request_hash_is_key_independent_and_param_order_independent(self) -> None:
        first = request_hash("historical_data", {"period": "1yr", "stock_name": "TCS"})
        second = request_hash("historical_data", {"stock_name": "TCS", "period": "1yr"})
        self.assertEqual(first, second)
        self.assertNotEqual(first, request_hash("historical_data", {"stock_name": "INFY"}))

    def test_null_and_empty_payloads_are_returned_not_raised(self) -> None:
        """Absent data is a caller-level status decision, not a transport error."""

        client = self._client(_Transport(_Response(200, None), _Response(200, [])))
        self.assertIsNone(client.request("company_news", params={"stock_name": "X"}).payload)
        self.assertEqual(client.request("trending").payload, [])

    def test_401_and_403_raise_authentication_error_without_retry(self) -> None:
        for code in (401, 403):
            transport = _Transport(_Response(code, {"error": "denied"}))
            client = self._client(transport)
            with self.assertRaises(AuthenticationError):
                client.request("stock", params={"name": "X"})
            self.assertEqual(len(transport.calls), 1)

    def test_429_raises_rate_limited_without_retry(self) -> None:
        transport = _Transport(_Response(429, {"error": "rate limit"}))
        client = self._client(transport)
        with self.assertRaises(RateLimitedError):
            client.request("stock", params={"name": "X"})
        self.assertEqual(len(transport.calls), 1)

    def test_422_is_terminal_and_not_retried(self) -> None:
        transport = _Transport(_Response(422, {"detail": "validation"}))
        client = self._client(transport)
        with self.assertRaises(ProviderError):
            client.request("stock_forecasts", params={"stock_id": "X"})
        self.assertEqual(len(transport.calls), 1)

    def test_5xx_is_retried_then_succeeds(self) -> None:
        transport = _Transport(_Response(503, {}), _Response(500, {}), _Response(200, {"ok": 1}))
        client = self._client(transport)
        response = client.request("indices")
        self.assertEqual(response.payload, {"ok": 1})
        self.assertEqual(response.attempts, 3)
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(client.budget.used, 1, "only the successful attempt is billed locally")

    def test_5xx_exhausting_attempts_raises(self) -> None:
        transport = _Transport(_Response(500, {}), _Response(500, {}), _Response(500, {}))
        client = self._client(transport)
        with self.assertRaises(ProviderError):
            client.request("indices")
        self.assertEqual(len(transport.calls), 3)

    def test_timeout_is_retried_then_succeeds(self) -> None:
        transport = _Transport(TimeoutError("read timeout"), _Response(200, {"ok": 1}))
        client = self._client(transport)
        self.assertEqual(client.request("ping").payload, {"ok": 1})
        self.assertEqual(len(transport.calls), 2)

    def test_non_json_body_raises_provider_error(self) -> None:
        client = self._client(_Transport(_Response(200, None, bad_json=True)))
        with self.assertRaises(ProviderError):
            client.request("stock", params={"name": "X"})

    def test_quota_headers_are_captured_when_present(self) -> None:
        transport = _Transport(
            _Response(200, {"ok": 1}, headers={"x-ratelimit-remaining": "17", "x-api-key": "leak"})
        )
        client = self._client(transport)
        response = client.request("usage")
        self.assertEqual(response.quota["x-ratelimit-remaining"], "17")
        self.assertNotIn("x-api-key", response.quota)

    def test_disabled_switch_and_missing_key_both_refuse_loudly(self) -> None:
        disabled = self._client(_Transport(), settings={"indian_api_enabled": False})
        with self.assertRaises(ProviderDisabledError):
            disabled.request("ping")

        keyless = self._client(_Transport(), settings={"indian_api_key": ""})
        with self.assertRaises(ProviderDisabledError):
            keyless.request("ping")

    def test_budget_refuses_before_the_request_is_made(self) -> None:
        transport = _Transport(_Response(200, {"ok": 1}), _Response(200, {"ok": 2}))
        client = self._client(transport, settings={"daily_request_budget": 1})

        client.request("ping")
        with self.assertRaises(BudgetExhaustedError):
            client.request("ping")
        self.assertEqual(len(transport.calls), 1, "the refused call never reached the network")

    def test_usage_reconciles_local_accounting_with_the_provider(self) -> None:
        transport = _Transport(_Response(200, {"total_requests": 120, "hard_limit": 500}))
        client = self._client(transport)
        client.usage()
        self.assertEqual(client.budget.used, 120)
        self.assertEqual(client.budget.daily_limit, 500)
        self.assertEqual(client.budget.remaining(), 380)


class BudgetTests(unittest.TestCase):
    def test_zero_limit_means_reconcile_not_unlimited_calls(self) -> None:
        budget = RequestBudget(daily_limit=0)
        self.assertTrue(budget.unlimited)
        self.assertIsNone(budget.remaining())
        budget.reconcile(total_requests=5, hard_limit=25)
        self.assertEqual(budget.daily_limit, 25)
        self.assertEqual(budget.remaining(), 20)

    def test_usage_never_moves_backwards_on_reconcile(self) -> None:
        budget = RequestBudget(daily_limit=25)
        budget.charge(10)
        budget.reconcile(total_requests=3, hard_limit=25)
        self.assertEqual(budget.used, 10, "a stale provider count must not licence extra calls")


class StatusContractTests(unittest.TestCase):
    def test_empty_is_a_success_and_error_is_not(self) -> None:
        self.assertTrue(ItemStatus(status="empty", source="indianapi").ok)
        self.assertFalse(ItemStatus(status="error", source="indianapi", reason="boom").ok)

    def test_unknown_status_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ItemStatus(status="finished", source="indianapi")  # type: ignore[arg-type]

    def test_result_reports_failed_items_and_node_shaped_payload(self) -> None:
        result = ProviderResult(
            records=(1, 2),
            statuses={
                "TCS": ItemStatus(status="loaded", source="indianapi", record_count=2),
                "XYZ": ItemStatus(status="error", source="indianapi", reason="404"),
            },
        )
        self.assertEqual(result.record_count, 2)
        self.assertEqual(result.failed_items, ("XYZ",))
        payload = result.status_payload()
        self.assertEqual(payload["TCS"]["status"], "loaded")
        self.assertEqual(payload["XYZ"]["reason"], "404")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
