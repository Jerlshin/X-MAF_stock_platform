"""Explicitly opt-in, paid EXA acceptance checks using disposable databases."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from investment_research.data.reference.aliases import CompanyAliasStore, build_default_aliases
from investment_research.data.evidence.store import NewsBudgetLedger, NewsStore
from investment_research.data.acquisition.web_search.exa import ExaSearchClient
from investment_research.data.acquisition.feeds.feeders.exa import ExaNewsFeeder
from investment_research.contracts.evidence import IngestionRequest


RUN_LIVE = os.getenv("RUN_EXA_LIVE_ACCEPTANCE", "").strip().lower() in {"1", "true", "yes"}
SAMPLE = (
    "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS",
    "SBIN.NS", "BHARTIARTL.NS", "LT.NS", "ITC.NS", "KOTAKBANK.NS",
    "AXISBANK.NS", "BAJFINANCE.NS", "HINDUNILVR.NS", "MARUTI.NS", "SUNPHARMA.NS",
    "TITAN.NS", "NTPC.NS", "ONGC.NS", "POWERGRID.NS", "ULTRACEMCO.NS",
    "ADANIPORTS.NS", "ASIANPAINT.NS", "BAJAJFINSV.NS", "NESTLEIND.NS", "WIPRO.NS",
    "HCLTECH.NS", "TECHM.NS", "TATAMOTORS.NS", "M&M.NS", "DRREDDY.NS",
)


@unittest.skipUnless(RUN_LIVE, "set RUN_EXA_LIVE_ACCEPTANCE=1 to authorize paid live checks")
class ExaLiveAcceptanceTests(unittest.TestCase):
    def test_paid_live_acceptance(self):
        if not ExaSearchClient().available:
            self.skipTest("EXA_API_KEY is required")
        with TemporaryDirectory() as directory:
            db = Path(directory) / "news.sqlite"
            store = NewsStore(db)
            aliases = CompanyAliasStore(db)
            alias_stats = build_default_aliases(aliases, target_size=500)
            self.assertGreaterEqual(alias_stats["canonical_name_coverage"], 0.95)
            self.assertGreaterEqual(alias_stats["nse"], 475)

            ledger = NewsBudgetLedger(db, daily_budget_usd=1.0)
            client = ExaSearchClient(cache_ttl_seconds=300)
            feeder = ExaNewsFeeder(
                client=client,
                enabled=True,
                store=store,
                alias_store=aliases,
                budget_ledger=ledger,
            )
            matched = 0
            for ticker in SAMPLE:
                signals = feeder.safe_fetch(IngestionRequest(ticker=ticker, lookback_days=30))
                matched += int(bool(signals))
            self.assertGreaterEqual(matched / len(SAMPLE), 0.80)

            remote_calls_before = store.fetch_kpis()["remote_call_count"]
            # Checkpoint coverage, rather than the HTTP client's memory cache,
            # must suppress all identical same-day paid calls.
            for ticker in SAMPLE:
                feeder.safe_fetch(IngestionRequest(ticker=ticker, lookback_days=30))
                self.assertEqual(feeder.last_fetch_status["remote_call_count"], 0)
            self.assertEqual(store.fetch_kpis()["remote_call_count"], remote_calls_before)

            aarti = aliases.resolve("AARTIPHARM.NS")
            self.assertIn("aarti pharmalabs", aarti.aliases)
            self.assertTrue(feeder.safe_fetch(IngestionRequest(ticker="AARTIPHARM.NS", lookback_days=30)))

            cost = ledger.status()["cost_usd"]
            fetch_cost = store.fetch_kpis()["cost_usd"]
            self.assertAlmostEqual(cost, fetch_cost, places=6)

        with TemporaryDirectory() as capped_directory:
            capped_db = Path(capped_directory) / "news.sqlite"
            capped_store = NewsStore(capped_db)
            capped_aliases = CompanyAliasStore(capped_db)
            build_default_aliases(capped_aliases, target_size=500)
            capped_ledger = NewsBudgetLedger(capped_db, daily_budget_usd=0.10)
            capped = ExaNewsFeeder(
                enabled=True,
                store=capped_store,
                alias_store=capped_aliases,
                budget_ledger=capped_ledger,
            )
            for ticker in SAMPLE:
                capped.safe_fetch(IngestionRequest(ticker=ticker, lookback_days=30))
                if capped.last_fetch_status["status"] == "budget-exhausted":
                    break
            self.assertLessEqual(capped_ledger.status()["cost_usd"], 0.10 + 1e-9)
            self.assertEqual(capped.last_fetch_status["status"], "budget-exhausted")


if __name__ == "__main__":
    unittest.main()
