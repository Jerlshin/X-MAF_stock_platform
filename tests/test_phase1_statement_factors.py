"""Edge-case and parity tests for Phase-1 statement-derived factors."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

from investment_research.analysis.fundamental.feature_builder import build_feature_row
from investment_research.data.fundamental.datasetBuilder import PriceLoader, SECFundamentalLoader
from investment_research.data.fundamental.factor_definitions import derive_statement_factors
from investment_research.contracts.fundamentals import FundamentalSnapshot


def complete_derived() -> dict:
    periods = ("2025-12-31", "2024-12-31")

    def values(current, previous):
        return dict(zip(periods, (current, previous)))

    return {
        "annual_total_assets": values(120.0, 100.0),
        "annual_total_liabilities": values(50.0, 45.0),
        "annual_retained_earnings": values(30.0, 25.0),
        "annual_current_assets": values(60.0, 50.0),
        "annual_current_liabilities": values(30.0, 30.0),
        "annual_total_debt": values(20.0, 25.0),
        "annual_shares_outstanding": values(100.0, 105.0),
        "annual_revenue": values(100.0, 90.0),
        "annual_gross_profit": values(50.0, 40.0),
        "annual_operating_income": values(20.0, 15.0),
        "annual_net_income": values(12.0, 8.0),
        "annual_operating_cash_flow": values(15.0, 10.0),
        "annual_capex": values(-10.0, -8.0),
        "annual_dividends_paid": values(-2.0, -1.5),
        "annual_stock_repurchases": values(-5.0, -3.0),
        "annual_stock_issuance": values(1.0, 2.0),
        "market_cap": 200.0,
    }


class StatementFactorDefinitionTests(unittest.TestCase):
    def test_all_phase1_factors_use_documented_formulas(self):
        factors = derive_statement_factors(complete_derived(), sector="Technology")

        self.assertAlmostEqual(factors["total_asset_growth"], 0.20)
        self.assertAlmostEqual(factors["capex_intensity"], 0.10)
        self.assertAlmostEqual(factors["accruals"], -3.0 / 110.0)
        self.assertAlmostEqual(factors["shares_outstanding_change"], -5.0 / 105.0)
        self.assertAlmostEqual(factors["dividend_yield"], 0.01)
        self.assertAlmostEqual(factors["buyback_yield"], 0.02)
        self.assertEqual(factors["piotroski_f_score"], 8)
        expected_z = 1.2 * (30 / 120) + 1.4 * (30 / 120) + 3.3 * (20 / 120) + 0.6 * (200 / 50) + (100 / 120)
        self.assertAlmostEqual(factors["altman_z"], expected_z)

    def test_missing_and_zero_inputs_fail_closed(self):
        factors = derive_statement_factors(
            {
                "annual_total_assets": {"2025-12-31": 100.0, "2024-12-31": 0.0},
                "annual_revenue": {"2025-12-31": 0.0},
                "market_cap": 0.0,
            },
            sector="Industrials",
        )

        for name in (
            "total_asset_growth",
            "capex_intensity",
            "accruals",
            "shares_outstanding_change",
            "dividend_yield",
            "buyback_yield",
            "piotroski_f_score",
            "altman_z",
        ):
            self.assertIsNone(factors[name], name)

    def test_financial_sector_suppresses_inapplicable_scores_only(self):
        factors = derive_statement_factors(complete_derived(), sector="Financial Services")

        self.assertIsNone(factors["piotroski_f_score"])
        self.assertIsNone(factors["altman_z"])
        self.assertAlmostEqual(factors["total_asset_growth"], 0.20)
        self.assertFalse(factors["piotroski_f_score_eligible"])
        self.assertTrue(factors["factor_warnings"])

    def test_period_maps_are_sorted_not_trusted_in_insertion_order(self):
        derived = complete_derived()
        derived["annual_total_assets"] = {"2024-12-31": 100.0, "2025-12-31": 120.0}
        self.assertAlmostEqual(
            derive_statement_factors(derived, sector="Technology")["total_asset_growth"],
            0.20,
        )

    def test_feature_builder_uses_shared_factor_output(self):
        derived = complete_derived()
        derived.update(
            {
                "annual_ebitda": {"2025-12-31": 25.0, "2024-12-31": 20.0},
                "annual_free_cash_flow": {"2025-12-31": 5.0, "2024-12-31": 4.0},
                "annual_cash": {"2025-12-31": 10.0, "2024-12-31": 8.0},
                "annual_equity": {"2025-12-31": 70.0, "2024-12-31": 60.0},
                "latest_revenue": 100.0,
                "latest_operating_income": 20.0,
                "latest_net_income": 12.0,
                "latest_ebitda": 25.0,
                "latest_free_cash_flow": 5.0,
                "latest_operating_cash_flow": 15.0,
                "latest_total_debt": 20.0,
                "latest_cash": 10.0,
                "latest_equity": 70.0,
                "latest_current_assets": 60.0,
                "latest_current_liabilities": 30.0,
            }
        )
        snapshot = FundamentalSnapshot(
            ticker="AAA",
            market="US",
            currency="USD",
            sector="Technology",
            industry="Software",
            as_of_date="2026-02-01",
            fiscal_period_end="2025-12-31",
            raw_statements={},
            derived_metrics=derived,
            missing_fields=[],
            eligibility_status="ELIGIBLE",
            eligibility_reasons=[],
            source_freshness={},
            data_quality_score=100.0,
        )

        row = build_feature_row(snapshot)

        self.assertAlmostEqual(row["accruals"], derive_statement_factors(derived, sector="Technology")["accruals"])
        self.assertEqual(row["key_metrics"]["piotroski_f_score"], 8)


class PointInTimeMarketValueTests(unittest.TestCase):
    def test_price_loader_returns_only_price_known_by_decision_date(self):
        loader = PriceLoader(["AAA"], {"Unknown": "SPY"}, "2024-01-01", "2024-12-31")
        loader._price_cache = pd.DataFrame(
            {"AAA": [10.0, 12.0, 99.0]},
            index=pd.to_datetime(["2024-01-01", "2024-01-03", "2024-02-01"]),
        )

        price, observed_at = loader.get_price_on_or_before("AAA", pd.Timestamp("2024-01-15"))

        self.assertEqual(price, 12.0)
        self.assertEqual(observed_at, pd.Timestamp("2024-01-03"))
        self.assertEqual(loader.get_price_on_or_before("MISSING", pd.Timestamp("2024-01-15")), (None, None))

    def test_sec_metrics_use_pit_price_and_filed_shares_not_current_metadata(self):
        price_loader = Mock()
        price_loader.get_price_on_or_before.return_value = (25.0, pd.Timestamp("2025-03-28"))
        loader = SECFundamentalLoader(
            use_secfsds=False,
            market="US",
            ticker_metadata={
                "AAA": {
                    "sector": "Technology",
                    "sector_as_of_date": "2025-01-01",
                    "sector_available_at": "2025-01-02",
                }
            },
            price_loader=price_loader,
        )
        latest = {
            "filed": 20250215,
            "period": 20241231,
            "revenue": 100.0,
            "net_income": 10.0,
            "operating_income": 15.0,
            "gross_profit": 50.0,
            "interest_expense": 2.0,
            "ebitda": 20.0,
            "total_assets": 120.0,
            "total_liabilities": 50.0,
            "retained_earnings": 30.0,
            "total_debt": 20.0,
            "equity": 70.0,
            "cash": 10.0,
            "current_assets": 60.0,
            "current_liabilities": 30.0,
            "shares_outstanding": 40.0,
            "ocf": 12.0,
            "capex": 5.0,
            "dividends_paid": 1.0,
            "stock_repurchases": 2.0,
            "stock_issuance": 0.0,
        }
        previous = dict(latest, filed=20240215, period=20231231, total_assets=100.0, shares_outstanding=42.0)
        filings = pd.DataFrame([{"id": 1}, {"id": 2}])

        with patch.object(loader, "_build_sec_filing_snapshot", side_effect=[latest, previous]), patch.object(
            loader, "_get_yf_metadata", side_effect=AssertionError("current metadata must not be read")
        ):
            metrics = loader._extract_metrics_from_filings(
                "AAA", filings, as_of_date=pd.Timestamp("2025-03-31")
            )

        self.assertIsNotNone(metrics)
        self.assertEqual(metrics["market_cap"], 1000.0)
        self.assertEqual(metrics["pe_ratio"], 100.0)
        self.assertEqual(metrics["price_as_of_date"], pd.Timestamp("2025-03-28"))
        self.assertEqual(metrics["fundamental_available_at"], pd.Timestamp("2025-02-15"))
        self.assertAlmostEqual(metrics["total_asset_growth"], 0.20)

    def test_us_auto_provider_has_no_current_data_fallback(self):
        loader = SECFundamentalLoader(use_secfsds=False, market="US", provider="auto")
        with patch.object(loader, "_load_from_yfinance", side_effect=AssertionError("unsafe fallback")):
            self.assertIsNone(loader.get_filing_fundamentals("AAA", pd.Timestamp("2025-03-31")))


if __name__ == "__main__":
    unittest.main()

