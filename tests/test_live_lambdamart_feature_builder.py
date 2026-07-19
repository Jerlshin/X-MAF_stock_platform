import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from investment_research.agents.fundamental.lambdamart_feature_contract import (
    DEFAULT_LAMBDAMART_FEATURE_COUNT,
    LambdamartFeatureContract,
    LambdamartFeatureContractError,
)
from investment_research.agents.fundamental.live_lambdamart_feature_builder import (
    build_live_lambdamart_feature_frame,
)
from investment_research.agents.fundamental.lambdamart_parity_harness import (
    build_live_style_frame_from_historical_query,
    run_historical_lambdamart_parity,
)
from investment_research.data.fundamental.schemas import FundamentalSnapshot


def make_snapshot(ticker: str, sector: str = "Technology") -> FundamentalSnapshot:
    periods = ["2025-12-31", "2024-12-31", "2023-12-31"]
    revenue = [600.0, 500.0, 420.0]
    operating_income = [180.0, 140.0, 110.0]
    net_income = [150.0, 120.0, 95.0]
    ebitda = [210.0, 170.0, 140.0]
    fcf = [130.0, 105.0, 80.0]
    ocf = [170.0, 135.0, 108.0]
    debt = [90.0, 95.0, 100.0]
    cash = [70.0, 64.0, 58.0]
    equity = [500.0, 450.0, 400.0]
    current_assets = [260.0, 230.0, 210.0]
    current_liabilities = [120.0, 115.0, 110.0]
    return FundamentalSnapshot(
        ticker=ticker,
        market="US",
        currency="USD",
        sector=sector,
        industry="Software",
        as_of_date="2026-05-04",
        fiscal_period_end=periods[0],
        raw_statements={
            "annual_balance_sheet": {
                periods[0]: {
                    "Total Assets": 900.0,
                }
            },
            "annual_income_statement": {
                periods[0]: {
                    "Gross Profit": 360.0,
                    "Interest Expense": 15.0,
                }
            },
        },
        derived_metrics={
            "annual_revenue": dict(zip(periods, revenue)),
            "annual_operating_income": dict(zip(periods, operating_income)),
            "annual_net_income": dict(zip(periods, net_income)),
            "annual_ebitda": dict(zip(periods, ebitda)),
            "annual_free_cash_flow": dict(zip(periods, fcf)),
            "annual_operating_cash_flow": dict(zip(periods, ocf)),
            "annual_total_debt": dict(zip(periods, debt)),
            "annual_cash": dict(zip(periods, cash)),
            "annual_equity": dict(zip(periods, equity)),
            "annual_current_assets": dict(zip(periods, current_assets)),
            "annual_current_liabilities": dict(zip(periods, current_liabilities)),
            "latest_revenue": revenue[0],
            "latest_operating_income": operating_income[0],
            "latest_net_income": net_income[0],
            "latest_ebitda": ebitda[0],
            "latest_free_cash_flow": fcf[0],
            "latest_operating_cash_flow": ocf[0],
            "latest_total_debt": debt[0],
            "latest_cash": cash[0],
            "latest_equity": equity[0],
            "latest_current_assets": current_assets[0],
            "latest_current_liabilities": current_liabilities[0],
            "market_cap": 1500.0,
            "pe_ratio_fallback": None,
            "pb_ratio_fallback": None,
        },
        missing_fields=[],
        eligibility_status="ELIGIBLE",
        eligibility_reasons=[],
        source_freshness={"annual_statement_age_days": 125},
        data_quality_score=95.0,
    )


class LambdamartFeatureContractTests(unittest.TestCase):
    def test_contract_loads_and_enforces_73_feature_count(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            artifact_dir = Path(tmpdir)
            feature_columns = [f"feature_{idx}" for idx in range(DEFAULT_LAMBDAMART_FEATURE_COUNT)]
            (artifact_dir / "feature_columns.json").write_text(json.dumps(feature_columns), encoding="utf-8")

            contract = LambdamartFeatureContract.from_artifact_dir(artifact_dir)

        self.assertEqual(len(contract.feature_columns), 73)

    def test_contract_rejects_wrong_feature_count(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            artifact_dir = Path(tmpdir)
            (artifact_dir / "feature_columns.json").write_text(json.dumps(["feature_a"]), encoding="utf-8")

            contract = LambdamartFeatureContract.from_artifact_dir(artifact_dir)
            frame = pd.DataFrame({"query_id": ["Q1"], "ticker": ["AAA"], "feature_a": [1.0]})

            with self.assertRaisesRegex(LambdamartFeatureContractError, "expected 73"):
                contract.validate_frame(frame)

    def test_contract_rejects_missing_non_numeric_and_duplicate_rows(self):
        contract = LambdamartFeatureContract.from_feature_columns(
            ["feature_a", "feature_b"],
            expected_feature_count=2,
        )
        frame = pd.DataFrame(
            {
                "query_id": ["Q1", "Q1"],
                "ticker": ["AAA", "AAA"],
                "feature_a": [1.0, 2.0],
                "feature_b": ["bad", "worse"],
            }
        )

        validation = contract.validate(frame)

        self.assertFalse(validation.ok)
        self.assertEqual(validation.non_numeric_features, ("feature_b",))
        self.assertEqual(validation.duplicate_query_ticker_rows, 1)


class LiveLambdamartFeatureBuilderTests(unittest.TestCase):
    def test_live_builder_outputs_contract_aligned_model_features(self):
        feature_columns = [
            "market_cap",
            "roe",
            "roa",
            "roic",
            "operating_margin",
            "fcf_conversion",
            "ocf_ebitda",
            "revenue_cagr",
            "revenue_accel",
            "eps_growth",
            "fcf_growth",
            "debt_to_equity",
            "current_ratio",
            "pe_ratio",
            "pb_ratio",
            "ev_ebitda",
            "price_to_fcf",
            "peg_ratio",
            "alpha_quality_growth",
            "alpha_efficient_growth",
            "alpha_value_quality",
            "alpha_fcf_momentum",
            "alpha_roic_spread",
            "regime_spy_3m_return",
        ]
        contract = LambdamartFeatureContract.from_feature_columns(feature_columns, expected_feature_count=len(feature_columns))
        regime_frame = pd.DataFrame(
            {
                "rebalance_date": pd.to_datetime(["2026-05-04"]),
                "regime_spy_3m_return": [0.08],
            }
        )

        frame = build_live_lambdamart_feature_frame(
            [make_snapshot("AAA"), make_snapshot("BBB")],
            as_of_date="2026-05-04",
            feature_contract=contract,
            regime_frame=regime_frame,
        )

        self.assertEqual(frame["query_id"].tolist(), ["20260504", "20260504"])
        self.assertEqual(frame["ticker"].tolist(), ["AAA", "BBB"])
        self.assertEqual(list(frame.columns[:2]), ["query_id", "ticker"])
        self.assertEqual(list(frame.columns[7: 7 + len(feature_columns)]), feature_columns)
        self.assertEqual(frame.shape[1], 7 + len(feature_columns))
        self.assertAlmostEqual(frame.loc[0, "market_cap"], 1500.0)
        self.assertAlmostEqual(frame.loc[0, "roe"], 150.0 / 500.0)
        self.assertAlmostEqual(frame.loc[0, "revenue_accel"], (600.0 - 500.0) / 500.0 - (500.0 - 420.0) / 420.0)
        self.assertAlmostEqual(frame.loc[0, "regime_spy_3m_return"], 0.08)

    def test_live_builder_fails_on_empty_snapshot_list(self):
        with self.assertRaisesRegex(ValueError, "At least one FundamentalSnapshot"):
            build_live_lambdamart_feature_frame([])


class LambdamartParityHarnessTests(unittest.TestCase):
    def test_parity_harness_replays_historical_query_and_matches_reference(self):
        feature_columns = [
            "market_cap",
            "roe",
            "revenue_accel",
            "alpha_quality_growth",
            "market_cap_sector_percentile",
            "roe_sector_zscore",
            "regime_spy_3m_return",
        ]
        contract = LambdamartFeatureContract.from_feature_columns(feature_columns, expected_feature_count=len(feature_columns))
        reference = pd.DataFrame(
            {
                "rebalance_date": pd.to_datetime(["2026-03-31", "2026-03-31", "2026-03-31"]),
                "query_id": ["20260331", "20260331", "20260331"],
                "query_id_mkt": ["20260331_US", "20260331_US", "20260331_US"],
                "query_id_sector": ["20260331_US_Technology"] * 3,
                "ticker": ["AAA", "BBB", "CCC"],
                "market": ["US", "US", "US"],
                "sector": ["Technology", "Technology", "Technology"],
                "market_cap": [100.0, 200.0, 300.0],
                "roe": [0.10, 0.20, 0.30],
                "revenue_accel": [0.01, 0.02, 0.03],
                "fcf_conversion": [0.8, 0.9, 1.0],
                "regime_spy_3m_return": [0.04, 0.04, 0.04],
            }
        )
        replayed = build_live_style_frame_from_historical_query(reference, feature_contract=contract)
        reference_aligned = contract.align_frame(reference, fill_missing_features=True, include_extra_columns=False)
        reference_aligned["alpha_quality_growth"] = replayed["alpha_quality_growth"]
        reference_aligned["market_cap_sector_percentile"] = replayed["market_cap_sector_percentile"]
        reference_aligned["roe_sector_zscore"] = replayed["roe_sector_zscore"]

        with tempfile.TemporaryDirectory() as tmpdir:
            raw_path = Path(tmpdir) / "raw.parquet"
            reference_aligned.to_parquet(raw_path, index=False)

            report = run_historical_lambdamart_parity(
                as_of_date="2026-03-31",
                raw_panel_path=raw_path,
                feature_contract=contract,
                tickers=["AAA"],
            )

        self.assertTrue(report.ok)
        self.assertEqual(report.row_count, 1)
        self.assertEqual(report.compared_tickers, ("AAA",))

    def test_parity_harness_reports_mismatches(self):
        feature_columns = ["alpha_quality_growth"]
        contract = LambdamartFeatureContract.from_feature_columns(feature_columns, expected_feature_count=len(feature_columns))
        reference = pd.DataFrame(
            {
                "rebalance_date": pd.to_datetime(["2026-03-31"]),
                "query_id": ["20260331"],
                "ticker": ["AAA"],
                "market": ["US"],
                "sector": ["Technology"],
                "roe": [0.20],
                "fcf_conversion": [0.80],
                "revenue_cagr": [0.10],
                "alpha_quality_growth": [999.0],
            }
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            raw_path = Path(tmpdir) / "raw.parquet"
            reference.to_parquet(raw_path, index=False)

            report = run_historical_lambdamart_parity(
                as_of_date="2026-03-31",
                raw_panel_path=raw_path,
                feature_contract=contract,
            )

        self.assertFalse(report.ok)
        self.assertGreater(report.mismatch_count, 0)


if __name__ == "__main__":
    unittest.main()
