import os
import tempfile
import unittest

from investment_research.data.fundamental.fetcher import FundamentalIngestionService
from investment_research.data.fundamental.store import SnapshotStore


class FakeTicker:
    def __init__(self, info, financials, balance_sheet, cashflow):
        self.info = info
        self.financials = financials
        self.balance_sheet = balance_sheet
        self.cashflow = cashflow
        self.quarterly_financials = {}
        self.quarterly_balance_sheet = {}
        self.quarterly_cashflow = {}


class FakeClient:
    def __init__(self, tickers):
        self._tickers = tickers

    def Ticker(self, symbol):
        return self._tickers[symbol]


def _base_us_ticker():
    return FakeTicker(
        info={
            "currency": "USD",
            "sector": "Technology",
            "industry": "Software",
            "marketCap": 1000.0,
            "sharesOutstanding": 100.0,
        },
        financials={
            "2024-12-31": {
                "Total Revenue": 500.0,
                "Operating Income": 120.0,
                "Net Income": 100.0,
                "EBITDA": 140.0,
            },
            "2023-12-31": {
                "Total Revenue": 440.0,
                "Operating Income": 100.0,
                "Net Income": 88.0,
                "EBITDA": 125.0,
            },
            "2022-12-31": {
                "Total Revenue": 380.0,
                "Operating Income": 80.0,
                "Net Income": 70.0,
                "EBITDA": 112.0,
            },
        },
        balance_sheet={
            "2024-12-31": {
                "Total Debt": 90.0,
                "Cash": 60.0,
                "Stockholders Equity": 400.0,
                "Current Assets": 220.0,
                "Current Liabilities": 110.0,
            },
            "2023-12-31": {
                "Total Debt": 85.0,
                "Cash": 50.0,
                "Stockholders Equity": 350.0,
                "Current Assets": 200.0,
                "Current Liabilities": 105.0,
            },
            "2022-12-31": {
                "Total Debt": 80.0,
                "Cash": 45.0,
                "Stockholders Equity": 310.0,
                "Current Assets": 190.0,
                "Current Liabilities": 100.0,
            },
        },
        cashflow={
            "2024-12-31": {
                "Free Cash Flow": 95.0,
                "Operating Cash Flow": 130.0,
            },
            "2023-12-31": {
                "Free Cash Flow": 86.0,
                "Operating Cash Flow": 120.0,
            },
            "2022-12-31": {
                "Free Cash Flow": 72.0,
                "Operating Cash Flow": 105.0,
            },
        },
    )


def _base_india_ticker():
    return FakeTicker(
        info={
            "currency": "INR",
            "sector": "Technology",
            "industry": "IT Services",
            "marketCap": 2000.0,
            "sharesOutstanding": 200.0,
        },
        financials={
            "2024-03-31": {
                "Total Revenue": 900.0,
                "Operating Income": 210.0,
                "Net Income": 180.0,
                "EBITDA": 250.0,
            },
            "2023-03-31": {
                "Total Revenue": 810.0,
                "Operating Income": 180.0,
                "Net Income": 155.0,
                "EBITDA": 220.0,
            },
            "2022-03-31": {
                "Total Revenue": 730.0,
                "Operating Income": 160.0,
                "Net Income": 135.0,
                "EBITDA": 200.0,
            },
        },
        balance_sheet={
            "2024-03-31": {
                "Total Debt": 100.0,
                "Cash": 170.0,
                "Stockholders Equity": 700.0,
                "Current Assets": 300.0,
                "Current Liabilities": 120.0,
            },
            "2023-03-31": {
                "Total Debt": 102.0,
                "Cash": 150.0,
                "Stockholders Equity": 650.0,
                "Current Assets": 280.0,
                "Current Liabilities": 115.0,
            },
            "2022-03-31": {
                "Total Debt": 105.0,
                "Cash": 140.0,
                "Stockholders Equity": 610.0,
                "Current Assets": 260.0,
                "Current Liabilities": 110.0,
            },
        },
        cashflow={
            "2024-03-31": {
                "Free Cash Flow": 175.0,
                "Operating Cash Flow": 220.0,
            },
            "2023-03-31": {
                "Free Cash Flow": 150.0,
                "Operating Cash Flow": 200.0,
            },
            "2022-03-31": {
                "Free Cash Flow": 120.0,
                "Operating Cash Flow": 170.0,
            },
        },
    )


class IngestionTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = SnapshotStore(os.path.join(self.tmpdir.name, "snapshots.db"))
        self.client = FakeClient(
            {
                "AAPL": _base_us_ticker(),
                "TCS.NS": _base_india_ticker(),
                "BROKEN": FakeTicker(
                    info={"currency": "USD", "sector": "Technology", "industry": "Software"},
                    financials={
                        "2024-12-31": {"Total Revenue": 100.0, "Net Income": 10.0},
                        "2023-12-31": {"Total Revenue": 95.0, "Net Income": 8.0},
                    },
                    balance_sheet={"2024-12-31": {"Stockholders Equity": -1.0}},
                    cashflow={"2024-12-31": {"Free Cash Flow": 5.0}},
                ),
            }
        )
        self.service = FundamentalIngestionService(store=self.store, client=self.client)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_us_ticker_ingests_successfully(self):
        snapshot = self.service.fetch_snapshot("AAPL", market="US", as_of_date="2026-04-17")
        self.assertEqual(snapshot.market, "US")
        self.assertEqual(snapshot.currency, "USD")
        self.assertEqual(snapshot.eligibility_status, "ELIGIBLE")
        self.assertEqual(snapshot.derived_metrics["latest_revenue"], 500.0)

    def test_india_ticker_ingests_successfully(self):
        snapshot = self.service.fetch_snapshot("TCS.NS", market="INDIA", as_of_date="2026-04-17")
        self.assertEqual(snapshot.market, "INDIA")
        self.assertEqual(snapshot.currency, "INR")
        self.assertEqual(snapshot.eligibility_status, "ELIGIBLE")
        self.assertEqual(snapshot.fiscal_period_end, "2024-03-31")

    def test_sparse_data_becomes_incomplete(self):
        snapshot = self.service.fetch_snapshot("BROKEN", market="US", as_of_date="2026-04-17")
        self.assertEqual(snapshot.eligibility_status, "INCOMPLETE")
        self.assertTrue(snapshot.eligibility_reasons)
        self.assertIn("latest_operating_income", snapshot.missing_fields)

    def test_snapshot_round_trips_through_store(self):
        snapshot = self.service.fetch_snapshot("AAPL", market="US", as_of_date="2026-04-17")
        loaded = self.store.load_snapshot("AAPL", "2026-04-17")
        self.assertIsNotNone(loaded)
        self.assertEqual(snapshot.to_dict(), loaded.to_dict())


if __name__ == "__main__":
    unittest.main()

