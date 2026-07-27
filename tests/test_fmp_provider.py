"""Offline contract tests for the FMP Stable fallback."""

from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from investment_research.data.fundamental.fetcher import FundamentalIngestionService
from investment_research.data.fundamental.fmp import (
    FMPStableClient,
    FMPYFinanceClientAdapter,
    fmp_symbol_candidates,
    merge_fundamental_snapshots,
)
from investment_research.data.fundamental.store import SnapshotStore


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return copy.deepcopy(self._payload)


class FakeFMPSession:
    def __init__(self):
        self.calls = []

    @staticmethod
    def _statement_rows(statement, period):
        annual_dates = ["2024-03-31", "2023-03-31", "2022-03-31"]
        quarter_dates = ["2025-03-31", "2024-12-31", "2024-09-30", "2024-06-30"]
        dates = annual_dates if period == "annual" else quarter_dates
        rows = []
        for index, period_end in enumerate(dates):
            scale = (3 - index) if period == "annual" else 1
            if statement == "income-statement":
                rows.append(
                    {
                        "date": period_end,
                        "revenue": 100.0 * scale,
                        "operatingIncome": 22.0 * scale,
                        "netIncome": 16.0 * scale,
                        "ebitda": 26.0 * scale,
                        "grossProfit": 42.0 * scale,
                    }
                )
            elif statement == "balance-sheet-statement":
                rows.append(
                    {
                        "date": period_end,
                        "totalDebt": 40.0,
                        "cashAndCashEquivalents": 20.0,
                        "totalStockholdersEquity": 120.0,
                        "totalCurrentAssets": 90.0,
                        "totalCurrentLiabilities": 45.0,
                        "totalAssets": 300.0,
                        "totalLiabilities": 180.0,
                        "retainedEarnings": 70.0,
                        "commonStockSharesOutstanding": 10.0,
                    }
                )
            else:
                rows.append(
                    {
                        "date": period_end,
                        "operatingCashFlow": 20.0 * scale,
                        "capitalExpenditure": -5.0 * scale,
                        "freeCashFlow": 15.0 * scale,
                        "dividendsPaid": -2.0 * scale,
                        "commonStockRepurchased": -1.0 * scale,
                        "commonStockIssued": 0.0,
                    }
                )
        return rows

    def get(self, url, *, params, timeout, headers):
        self.calls.append(
            {
                "url": url,
                "params": dict(params),
                "timeout": timeout,
                "headers": dict(headers),
            }
        )
        self.assert_has_key(headers)
        if "apikey" in params:
            raise AssertionError("API key must not be placed in URL query parameters")
        endpoint = url.rstrip("/").rsplit("/", 1)[-1]
        symbol = params.get("symbol")
        if endpoint == "profile":
            payload = (
                [
                    {
                        "symbol": "RELIANCE.NS",
                        "currency": "INR",
                        "sector": "Energy",
                        "industry": "Oil & Gas",
                        "marketCap": 2_000.0,
                    }
                ]
                if symbol == "RELIANCE.NS"
                else []
            )
        elif endpoint == "quote":
            payload = [
                {
                    "symbol": symbol,
                    "marketCap": 2_100.0,
                    "sharesOutstanding": 10.0,
                    "pe": 20.0,
                    "priceToBookRatio": 2.0,
                }
            ]
        elif endpoint in {
            "income-statement",
            "balance-sheet-statement",
            "cash-flow-statement",
        }:
            payload = self._statement_rows(endpoint, params["period"])
        elif endpoint == "historical-price-eod":
            payload = []
        else:
            payload = []
        return FakeResponse(payload)

    @staticmethod
    def assert_has_key(headers):
        if headers.get("apikey") != "unit-secret":
            raise AssertionError("API key was not passed to the fake FMP request")


class FMPProviderTests(unittest.TestCase):
    def test_india_symbol_candidates_preserve_nse_first(self):
        candidates = fmp_symbol_candidates("RELIANCE.NS", "INDIA")
        self.assertEqual(candidates[0], "RELIANCE.NS")
        self.assertIn("RELIANCE.NSE", candidates)
        self.assertIn("RELIANCE.BO", candidates)

    def test_stable_adapter_reuses_fundamental_snapshot_pipeline(self):
        session = FakeFMPSession()
        client = FMPStableClient("unit-secret", session=session)
        with tempfile.TemporaryDirectory() as tmpdir:
            service = FundamentalIngestionService(
                store=SnapshotStore(str(Path(tmpdir) / "fundamentals.sqlite")),
                client=FMPYFinanceClientAdapter(client, "INDIA"),
                enable_screener_fallback=False,
            )
            snapshot = service.fetch_snapshot(
                "RELIANCE.NS",
                "INDIA",
                as_of_date="2025-04-15",
                persist=False,
            )

        self.assertEqual(snapshot.source_version, "fmp_stable")
        self.assertEqual(snapshot.currency, "INR")
        self.assertEqual(snapshot.sector, "Energy")
        self.assertEqual(
            snapshot.derived_metrics["annual_revenue"]["2024-03-31"],
            300.0,
        )
        self.assertEqual(snapshot.derived_metrics["market_cap"], 2_100.0)
        self.assertEqual(
            snapshot.source_freshness["provider_symbol"],
            "RELIANCE.NS",
        )
        self.assertTrue(
            all(
                str(record["source"]).startswith("fmp_stable:")
                for record in snapshot.field_provenance.values()
            )
        )
        self.assertTrue(session.calls)
        self.assertNotIn("unit-secret", session.calls[0]["url"])

    def test_merge_fills_only_missing_primary_fields_and_records_provenance(self):
        client = FMPStableClient("unit-secret", session=FakeFMPSession())
        with tempfile.TemporaryDirectory() as tmpdir:
            fmp_snapshot = FundamentalIngestionService(
                store=SnapshotStore(str(Path(tmpdir) / "fundamentals.sqlite")),
                client=FMPYFinanceClientAdapter(client, "INDIA"),
                enable_screener_fallback=False,
            ).fetch_snapshot(
                "RELIANCE.NS",
                "INDIA",
                as_of_date="2025-04-15",
                persist=False,
            )

        metrics = copy.deepcopy(fmp_snapshot.derived_metrics)
        original_revenue = metrics["latest_revenue"]
        metrics["latest_cash"] = None
        primary = replace(
            fmp_snapshot,
            derived_metrics=metrics,
            missing_fields=["latest_cash"],
            source_version="yfinance",
            field_provenance={
                key: value
                for key, value in fmp_snapshot.field_provenance.items()
                if key != "latest_cash"
            },
        )
        merged, fields = merge_fundamental_snapshots(primary, fmp_snapshot)

        self.assertEqual(merged.derived_metrics["latest_revenue"], original_revenue)
        self.assertEqual(
            merged.derived_metrics["latest_cash"],
            fmp_snapshot.derived_metrics["latest_cash"],
        )
        self.assertIn("latest_cash", fields)
        self.assertNotIn("latest_cash", merged.missing_fields)
        self.assertIn("fmp_fallback", merged.source_freshness)
        self.assertIn(
            "latest_cash",
            merged.source_freshness["fmp_fallback"]["fallback_core_fields"],
        )
        self.assertEqual(merged.source_version, "yfinance+fmp_stable")

    def test_live_loader_automatically_uses_configured_fmp_for_yfinance_gaps(self):
        from investment_research.orchestration.live_runner import (
            load_fundamental_snapshots,
        )

        class EmptyTicker:
            info = {"currency": "INR"}
            financials = pd.DataFrame()
            balance_sheet = pd.DataFrame()
            cashflow = pd.DataFrame()
            quarterly_financials = pd.DataFrame()
            quarterly_balance_sheet = pd.DataFrame()
            quarterly_cashflow = pd.DataFrame()

        class EmptyYFinance:
            @staticmethod
            def Ticker(_symbol):
                return EmptyTicker()

        fmp_client = FMPStableClient("unit-secret", session=FakeFMPSession())
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            sys.modules,
            {"yfinance": EmptyYFinance()},
        ), patch.object(
            FMPStableClient,
            "from_environment",
            return_value=fmp_client,
        ):
            snapshots, statuses, errors = load_fundamental_snapshots(
                ["RELIANCE.NS"],
                market="INDIA",
                db_path=Path(tmpdir) / "fundamentals.sqlite",
                screener_import_db_path=Path(tmpdir) / "no-screener.sqlite",
                as_of_date="2025-04-15",
            )

        self.assertFalse(errors)
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].source_version, "yfinance+fmp_stable")
        self.assertIn("fmp_fallback:", statuses["RELIANCE.NS"])
        self.assertFalse(snapshots[0].missing_fields)


if __name__ == "__main__":
    unittest.main()
