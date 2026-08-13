import unittest
from unittest.mock import patch

import pandas as pd

from investment_research.agents.fundamental.feature_builder import build_feature_row
from investment_research.agents.fundamental.llm_explanation import LLMExplanationService
from investment_research.agents.fundamental.pipeline import run_fundamental_agent
from investment_research.data.fundamental.schemas import FundamentalSnapshot


def make_snapshot(
    ticker,
    market,
    sector,
    market_cap,
    revenue_values,
    operating_income_values,
    net_income_values,
    ebitda_values,
    fcf_values,
    ocf_values,
    debt_values,
    cash_values,
    equity_values,
    current_assets_values,
    current_liabilities_values,
    eligibility_status="ELIGIBLE",
    reasons=None,
):
    periods = ["2024-12-31", "2023-12-31", "2022-12-31"]
    return FundamentalSnapshot(
        ticker=ticker,
        market=market,
        currency="USD" if market == "US" else "INR",
        sector=sector,
        industry="Software",
        as_of_date="2026-04-17",
        fiscal_period_end=periods[0],
        raw_statements={},
        derived_metrics={
            "annual_revenue": dict(zip(periods, revenue_values)),
            "annual_operating_income": dict(zip(periods, operating_income_values)),
            "annual_net_income": dict(zip(periods, net_income_values)),
            "annual_ebitda": dict(zip(periods, ebitda_values)),
            "annual_free_cash_flow": dict(zip(periods, fcf_values)),
            "annual_operating_cash_flow": dict(zip(periods, ocf_values)),
            "annual_total_debt": dict(zip(periods, debt_values)),
            "annual_cash": dict(zip(periods, cash_values)),
            "annual_equity": dict(zip(periods, equity_values)),
            "annual_current_assets": dict(zip(periods, current_assets_values)),
            "annual_current_liabilities": dict(zip(periods, current_liabilities_values)),
            "latest_revenue": revenue_values[0],
            "latest_operating_income": operating_income_values[0],
            "latest_net_income": net_income_values[0],
            "latest_ebitda": ebitda_values[0],
            "latest_free_cash_flow": fcf_values[0],
            "latest_operating_cash_flow": ocf_values[0],
            "latest_total_debt": debt_values[0],
            "latest_cash": cash_values[0],
            "latest_equity": equity_values[0],
            "latest_current_assets": current_assets_values[0],
            "latest_current_liabilities": current_liabilities_values[0],
            "market_cap": market_cap,
            "pe_ratio_fallback": None,
            "pb_ratio_fallback": None,
        },
        missing_fields=[],
        eligibility_status=eligibility_status,
        eligibility_reasons=list(reasons or []),
        source_freshness={"annual_statement_age_days": 130},
        data_quality_score=92.0,
    )


class FundamentalAgentTests(unittest.TestCase):
    def test_feature_builder_computes_key_ratios(self):
        snapshot = make_snapshot(
            ticker="AAPL",
            market="US",
            sector="Technology",
            market_cap=1000.0,
            revenue_values=[500.0, 440.0, 380.0],
            operating_income_values=[120.0, 100.0, 80.0],
            net_income_values=[100.0, 88.0, 70.0],
            ebitda_values=[140.0, 125.0, 112.0],
            fcf_values=[95.0, 86.0, 72.0],
            ocf_values=[130.0, 120.0, 105.0],
            debt_values=[90.0, 85.0, 80.0],
            cash_values=[60.0, 50.0, 45.0],
            equity_values=[400.0, 350.0, 310.0],
            current_assets_values=[220.0, 200.0, 190.0],
            current_liabilities_values=[110.0, 105.0, 100.0],
        )
        row = build_feature_row(snapshot)
        self.assertAlmostEqual(row["roe"], 0.25)
        self.assertAlmostEqual(row["operating_margin"], 0.24)
        self.assertAlmostEqual(row["fcf_conversion"], 0.95)
        self.assertAlmostEqual(row["debt_to_equity"], 0.225)
        self.assertAlmostEqual(row["price_to_fcf"], 1000.0 / 95.0)

    def test_scoring_falls_back_to_market_not_cross_market(self):
        us_tech = make_snapshot("US1", "US", "Technology", 1000.0, [500.0, 450.0, 400.0], [150.0, 120.0, 100.0], [120.0, 100.0, 90.0], [160.0, 140.0, 120.0], [130.0, 100.0, 90.0], [170.0, 145.0, 125.0], [80.0, 82.0, 84.0], [50.0, 48.0, 46.0], [500.0, 460.0, 430.0], [220.0, 210.0, 200.0], [110.0, 108.0, 105.0])
        us_fin = make_snapshot("US2", "US", "Financials", 1300.0, [480.0, 430.0, 390.0], [110.0, 100.0, 88.0], [90.0, 82.0, 75.0], [140.0, 132.0, 118.0], [70.0, 68.0, 65.0], [120.0, 115.0, 110.0], [140.0, 135.0, 130.0], [40.0, 38.0, 36.0], [420.0, 410.0, 400.0], [190.0, 185.0, 180.0], [130.0, 128.0, 125.0])
        india_extreme = make_snapshot("IN1", "INDIA", "Technology", 10000.0, [900.0, 810.0, 730.0], [400.0, 350.0, 320.0], [350.0, 320.0, 290.0], [450.0, 410.0, 370.0], [300.0, 270.0, 240.0], [420.0, 390.0, 360.0], [20.0, 22.0, 24.0], [300.0, 280.0, 260.0], [1500.0, 1400.0, 1300.0], [500.0, 480.0, 460.0], [120.0, 118.0, 116.0])

        baseline = {output.ticker: output for output in run_fundamental_agent([us_tech, us_fin])}
        with_india = {output.ticker: output for output in run_fundamental_agent([us_tech, us_fin, india_extreme])}
        self.assertAlmostEqual(baseline["US1"].alpha_score, with_india["US1"].alpha_score)
        self.assertAlmostEqual(baseline["US2"].alpha_score, with_india["US2"].alpha_score)
        self.assertEqual(with_india["IN1"].alpha_score, 0.0)
        self.assertEqual(with_india["IN1"].eligibility_status, "INSUFFICIENT_PEERS")
        self.assertNotEqual(with_india["US1"].market, with_india["IN1"].market)

    def test_incomplete_snapshot_still_emits_structured_output(self):
        incomplete = make_snapshot(
            ticker="BAD",
            market="US",
            sector="Technology",
            market_cap=500.0,
            revenue_values=[100.0, 95.0, 90.0],
            operating_income_values=[None, None, None],
            net_income_values=[10.0, 8.0, 7.0],
            ebitda_values=[20.0, 18.0, 15.0],
            fcf_values=[-5.0, 2.0, 4.0],
            ocf_values=[6.0, 7.0, 8.0],
            debt_values=[100.0, 90.0, 80.0],
            cash_values=[5.0, 4.0, 3.0],
            equity_values=[50.0, 45.0, 40.0],
            current_assets_values=[40.0, 38.0, 36.0],
            current_liabilities_values=[50.0, 48.0, 47.0],
            eligibility_status="INCOMPLETE",
            reasons=["More than 35% of core fields are missing."],
        )
        output = run_fundamental_agent([incomplete])[0]
        self.assertEqual(output.eligibility_status, "INCOMPLETE")
        self.assertEqual(output.confidence, "low")
        self.assertTrue(output.red_flags)

    def test_pipeline_merges_optional_model_scores_by_ticker(self):
        class FakeModelScorer:
            def score_universe(self, _feature_frame):
                return pd.DataFrame(
                    {
                        "ticker": ["AAPL"],
                        "model_score_12m": [0.8],
                        "model_score_blend": [0.6],
                        "model_rank_12m": [1.0],
                        "model_rank_blend": [0.8],
                        "model_ensemble_score": [1.2],
                        "model_ensemble_rank": [1.0],
                        "model_rank_gap": [0.2],
                        "model_consensus_flag": [True],
                        "model_disagreement_flag": [False],
                        "model_confidence_bucket": ["HIGH"],
                        "model_ensemble_method": ["weighted_rank_60_40"],
                        "model_artifact_versions": [{"primary": "test"}],
                        "model_regime_gate_pass": [False],
                    }
                )

        aapl = make_snapshot(
            ticker="AAPL",
            market="US",
            sector="Technology",
            market_cap=1000.0,
            revenue_values=[500.0, 450.0, 400.0],
            operating_income_values=[150.0, 120.0, 100.0],
            net_income_values=[120.0, 100.0, 90.0],
            ebitda_values=[160.0, 140.0, 120.0],
            fcf_values=[130.0, 100.0, 90.0],
            ocf_values=[170.0, 145.0, 125.0],
            debt_values=[80.0, 82.0, 84.0],
            cash_values=[50.0, 48.0, 46.0],
            equity_values=[500.0, 460.0, 430.0],
            current_assets_values=[220.0, 210.0, 200.0],
            current_liabilities_values=[110.0, 108.0, 105.0],
        )
        msft = make_snapshot(
            ticker="MSFT",
            market="US",
            sector="Technology",
            market_cap=1200.0,
            revenue_values=[480.0, 440.0, 410.0],
            operating_income_values=[100.0, 95.0, 90.0],
            net_income_values=[85.0, 80.0, 75.0],
            ebitda_values=[130.0, 126.0, 120.0],
            fcf_values=[60.0, 58.0, 56.0],
            ocf_values=[100.0, 98.0, 94.0],
            debt_values=[130.0, 128.0, 126.0],
            cash_values=[40.0, 39.0, 38.0],
            equity_values=[430.0, 420.0, 410.0],
            current_assets_values=[180.0, 178.0, 176.0],
            current_liabilities_values=[120.0, 118.0, 116.0],
        )

        outputs = {
            output.ticker: output
            for output in run_fundamental_agent(
                [aapl, msft],
                model_feature_frame=pd.DataFrame({"ticker": ["AAPL"]}),
                model_scorer=FakeModelScorer(),
            )
        }

        self.assertEqual(outputs["AAPL"].model_confidence_bucket, "HIGH")
        self.assertEqual(outputs["AAPL"].model_ensemble_method, "weighted_rank_60_40")
        self.assertIsNone(outputs["MSFT"].model_ensemble_rank)

        aapl_signal = outputs["AAPL"].model_signal()
        self.assertIsNotNone(aapl_signal)
        self.assertEqual(aapl_signal["signal_type"], "validated_ensemble_rank")
        self.assertFalse(aapl_signal["is_forecast"])
        self.assertEqual(aapl_signal["confidence_bucket"], "HIGH")
        self.assertEqual(aapl_signal["ensemble_method"], "weighted_rank_60_40")
        self.assertAlmostEqual(aapl_signal["ensemble_rank"], 1.0)
        self.assertTrue(aapl_signal["consensus"])
        self.assertFalse(aapl_signal["disagreement"])
        self.assertFalse(aapl_signal["regime_gate_pass"])
        self.assertIsNone(outputs["MSFT"].model_signal())
        self.assertEqual(outputs["AAPL"].to_dict()["model_signal"], aapl_signal)

        aapl_narrative = outputs["AAPL"].to_narrative()
        msft_narrative = outputs["MSFT"].to_narrative()
        self.assertIn("Model signal:", aapl_narrative)
        self.assertIn("weighted_rank_60_40", aapl_narrative)
        self.assertIn("HIGH model confidence", aapl_narrative)
        self.assertIn("not a factual forecast", aapl_narrative)
        self.assertIn("Current regime gate is failing", aapl_narrative)
        self.assertNotIn("Model signal:", msft_narrative)

    def test_pipeline_uses_market_specific_default_model_scorer(self):
        class FakeModelScorer:
            def score_universe(self, _feature_frame):
                return pd.DataFrame(
                    {
                        "ticker": ["TCS.NS"],
                        "model_score_12m": [0.7],
                        "model_score_blend": [0.8],
                        "model_rank_12m": [1.0],
                        "model_rank_blend": [1.0],
                        "model_ensemble_score": [1.0],
                        "model_ensemble_rank": [1.0],
                        "model_rank_gap": [0.0],
                        "model_consensus_flag": [True],
                        "model_disagreement_flag": [False],
                        "model_confidence_bucket": ["HIGH"],
                        "model_ensemble_method": ["weighted_rank_60_40"],
                        "model_artifact_versions": [{"primary": "india-test"}],
                        "model_regime_gate_pass": [None],
                    }
                )

        tcs = make_snapshot(
            ticker="TCS.NS",
            market="INDIA",
            sector="Technology",
            market_cap=1000.0,
            revenue_values=[500.0, 450.0, 400.0],
            operating_income_values=[150.0, 120.0, 100.0],
            net_income_values=[120.0, 100.0, 90.0],
            ebitda_values=[160.0, 140.0, 120.0],
            fcf_values=[130.0, 100.0, 90.0],
            ocf_values=[170.0, 145.0, 125.0],
            debt_values=[80.0, 82.0, 84.0],
            cash_values=[50.0, 48.0, 46.0],
            equity_values=[500.0, 460.0, 430.0],
            current_assets_values=[220.0, 210.0, 200.0],
            current_liabilities_values=[110.0, 108.0, 105.0],
        )

        with patch(
            "investment_research.agents.fundamental.runner.ModelScoringService.for_market",
            return_value=FakeModelScorer(),
        ) as mocked:
            outputs = run_fundamental_agent(
                [tcs],
                model_feature_frame=pd.DataFrame({"ticker": ["TCS.NS"]}),
                market="INDIA",
            )

        mocked.assert_called_once_with("INDIA")
        self.assertEqual(outputs[0].model_confidence_bucket, "HIGH")
        self.assertEqual(outputs[0].model_artifact_versions["primary"], "india-test")

    def test_runner_can_attach_optional_llm_explanation(self):
        class FakeTextClient:
            def __init__(self):
                self.prompts = []

            def generate(self, system_prompt, user_prompt):
                self.prompts.append((system_prompt, user_prompt))
                return "LLM explanation from bounded payload."

        aapl = make_snapshot(
            ticker="AAPL",
            market="US",
            sector="Technology",
            market_cap=1000.0,
            revenue_values=[500.0, 450.0, 400.0],
            operating_income_values=[150.0, 120.0, 100.0],
            net_income_values=[120.0, 100.0, 90.0],
            ebitda_values=[160.0, 140.0, 120.0],
            fcf_values=[130.0, 100.0, 90.0],
            ocf_values=[170.0, 145.0, 125.0],
            debt_values=[80.0, 82.0, 84.0],
            cash_values=[50.0, 48.0, 46.0],
            equity_values=[500.0, 460.0, 430.0],
            current_assets_values=[220.0, 210.0, 200.0],
            current_liabilities_values=[110.0, 108.0, 105.0],
        )
        msft = make_snapshot(
            ticker="MSFT",
            market="US",
            sector="Technology",
            market_cap=1200.0,
            revenue_values=[480.0, 440.0, 410.0],
            operating_income_values=[100.0, 95.0, 90.0],
            net_income_values=[85.0, 80.0, 75.0],
            ebitda_values=[130.0, 126.0, 120.0],
            fcf_values=[60.0, 58.0, 56.0],
            ocf_values=[100.0, 98.0, 94.0],
            debt_values=[130.0, 128.0, 126.0],
            cash_values=[40.0, 39.0, 38.0],
            equity_values=[430.0, 420.0, 410.0],
            current_assets_values=[180.0, 178.0, 176.0],
            current_liabilities_values=[120.0, 118.0, 116.0],
        )
        fake_client = FakeTextClient()

        outputs = run_fundamental_agent(
            [aapl, msft],
            llm_explanation_service=LLMExplanationService(client=fake_client),
            llm_explanation_limit=1,
        )

        self.assertEqual(outputs[0].llm_explanation, "LLM explanation from bounded payload.")
        self.assertIsNone(outputs[1].llm_explanation)
        self.assertEqual(len(fake_client.prompts), 1)
        self.assertIn("Agent payload JSON", fake_client.prompts[0][1])


if __name__ == "__main__":
    unittest.main()
