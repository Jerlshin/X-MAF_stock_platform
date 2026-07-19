import unittest

import numpy as np
import pandas as pd

from investment_research.orchestration.regime.feature_builder import _compute_adx_14


def make_ohlc(close_values):
    close = pd.Series(close_values, index=pd.date_range("2024-01-01", periods=len(close_values), freq="B"))
    return pd.DataFrame(
        {
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
        },
        index=close.index,
    )


class RegimeAdxTests(unittest.TestCase):
    def test_adx_returns_none_with_insufficient_history(self):
        frame = make_ohlc(np.linspace(100.0, 110.0, 80))

        self.assertIsNone(_compute_adx_14(frame))

    def test_flat_sideways_data_has_low_adx(self):
        values = np.full(220, 100.0)
        frame = make_ohlc(values)

        adx = _compute_adx_14(frame)

        self.assertIsNotNone(adx)
        self.assertLess(adx, 20.0)

    def test_sustained_trending_data_has_sane_adx(self):
        frame = make_ohlc(np.linspace(100.0, 180.0, 220))

        adx = _compute_adx_14(frame)

        self.assertIsNotNone(adx)
        self.assertGreater(adx, 25.0)


if __name__ == "__main__":
    unittest.main()
