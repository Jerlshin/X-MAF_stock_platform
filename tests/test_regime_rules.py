import unittest

from investment_research.orchestration.regime.engine import RegimeClassifierEngine
from investment_research.orchestration.regime.rules import (
    classify_equity_trend,
    classify_macro_growth,
    classify_overall,
    classify_rates,
    classify_volatility,
)
from investment_research.orchestration.regime.schemas import RegimeFeatures


class RegimeRulesTests(unittest.TestCase):
    def test_bull_normal_vol_classifies_risk_on(self):
        features = RegimeFeatures(
            index_return_6m=0.12,
            drawdown_6m=-0.04,
            vix_level=18.0,
            vix_low_threshold=15.0,
            vix_high_threshold=25.0,
        )

        output = RegimeClassifierEngine().run(features=features)

        self.assertEqual(output.equity_trend_regime, "BULL")
        self.assertEqual(output.volatility_regime, "NORMAL_VOL")
        self.assertEqual(output.overall_regime, "RISK_ON")
        self.assertIn("index_return_6m=12.00% > 8%", " ".join(output.drivers))

    def test_bear_classifies_risk_off(self):
        equity = classify_equity_trend(RegimeFeatures(index_return_6m=-0.10, drawdown_6m=-0.12))
        overall = classify_overall(equity.regime, "NORMAL_VOL")

        self.assertEqual(equity.regime, "BEAR")
        self.assertEqual(overall.regime, "RISK_OFF")

    def test_high_vol_classifies_risk_off(self):
        volatility = classify_volatility(
            RegimeFeatures(vix_level=27.0, vix_low_threshold=15.0, vix_high_threshold=25.0)
        )
        overall = classify_overall("SIDEWAYS", volatility.regime)

        self.assertEqual(volatility.regime, "HIGH_VOL")
        self.assertEqual(overall.regime, "RISK_OFF")

    def test_sideways_with_low_adx_adds_driver(self):
        equity = classify_equity_trend(RegimeFeatures(index_return_6m=0.02, drawdown_6m=-0.05, adx_14=14.5))

        self.assertEqual(equity.regime, "SIDEWAYS")
        self.assertTrue(any("adx_14=14.50 < 20" in driver for driver in equity.drivers))

    def test_rates_rules(self):
        self.assertEqual(classify_rates(RegimeFeatures(rate_change_6m=0.60)).regime, "TIGHTENING")
        self.assertEqual(classify_rates(RegimeFeatures(rate_change_6m=-0.60)).regime, "EASING")
        self.assertEqual(classify_rates(RegimeFeatures(rate_change_6m=0.10)).regime, "NEUTRAL")
        self.assertEqual(classify_rates(RegimeFeatures()).regime, "UNKNOWN")

    def test_missing_equity_and_volatility_return_unknown_overall(self):
        output = RegimeClassifierEngine().run(features=RegimeFeatures())

        self.assertEqual(output.equity_trend_regime, "UNKNOWN")
        self.assertEqual(output.volatility_regime, "UNKNOWN")
        self.assertEqual(output.overall_regime, "UNKNOWN")
        self.assertEqual(output.confidence, 0.0)

    def test_inverted_curve_classifies_macro_contraction(self):
        macro = classify_macro_growth(RegimeFeatures(yield_curve_slope=-0.15))

        self.assertEqual(macro.regime, "CONTRACTION")
        self.assertTrue(any("inverted curve" in driver for driver in macro.drivers))

    def test_macro_growth_labels_cover_recovery_expansion_and_slowdown(self):
        self.assertEqual(
            classify_macro_growth(RegimeFeatures(yield_curve_slope=0.40, rate_change_6m=-0.30)).regime,
            "RECOVERY",
        )
        self.assertEqual(
            classify_macro_growth(RegimeFeatures(yield_curve_slope=0.40, rate_change_6m=0.00)).regime,
            "EXPANSION",
        )
        self.assertEqual(
            classify_macro_growth(RegimeFeatures(yield_curve_slope=0.40, rate_change_6m=0.30)).regime,
            "SLOWDOWN",
        )

    def test_macro_growth_boundaries_and_missing_data(self):
        self.assertEqual(classify_macro_growth(RegimeFeatures()).regime, "UNKNOWN")
        self.assertEqual(classify_macro_growth(RegimeFeatures(yield_curve_slope=0.40)).regime, "UNKNOWN")
        self.assertEqual(
            classify_macro_growth(RegimeFeatures(yield_curve_slope=0.40, rate_change_6m=-0.25)).regime,
            "EXPANSION",
        )
        self.assertEqual(
            classify_macro_growth(RegimeFeatures(yield_curve_slope=0.40, rate_change_6m=0.25)).regime,
            "EXPANSION",
        )
        self.assertEqual(
            classify_macro_growth(RegimeFeatures(yield_curve_slope=-0.10, rate_change_6m=0.00)).regime,
            "SLOWDOWN",
        )
        self.assertEqual(
            classify_macro_growth(RegimeFeatures(yield_curve_slope=-0.05, rate_change_6m=-0.30)).regime,
            "RECOVERY",
        )

    def test_engine_reaches_full_confidence_when_macro_growth_is_available(self):
        output = RegimeClassifierEngine().run(
            features=RegimeFeatures(
                index_return_6m=0.12,
                drawdown_6m=-0.04,
                vix_level=18.0,
                vix_low_threshold=15.0,
                vix_high_threshold=25.0,
                rate_change_6m=0.00,
                yield_curve_slope=0.40,
            )
        )

        self.assertEqual(output.macro_growth_regime, "EXPANSION")
        self.assertEqual(output.confidence, 1.0)


if __name__ == "__main__":
    unittest.main()
