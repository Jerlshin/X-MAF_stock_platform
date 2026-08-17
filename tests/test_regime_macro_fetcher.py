import unittest

import pandas as pd

from investment_research.data.acquisition.us.market_data import (
    fetch_fred_macro_frame as fetch_macro_frame,
)


class RegimeMacroFetcherTests(unittest.TestCase):
    def test_fetch_macro_frame_uses_mocked_fred_csv(self):
        dates = ["2024-01-31", "2024-02-29", "2024-03-31", "2024-04-30", "2024-05-31", "2024-06-30", "2024-07-31"]
        payloads = {
            "DGS10": [4.0, 4.1, 4.2, 4.1, 4.0, 3.9, 3.8],
            "DGS2": [4.5, 4.5, 4.5, 4.4, 4.3, 4.2, 4.1],
            "FEDFUNDS": [5.0, 5.0, 5.0, 5.1, 5.2, 5.4, 5.7],
        }

        def fake_read_csv(url):
            series_id = url.split("id=")[-1]
            return pd.DataFrame({"observation_date": dates, series_id: payloads[series_id]})

        frame = fetch_macro_frame("2024-01-01", "2024-08-01", read_csv=fake_read_csv)

        self.assertIn("yield_curve_slope", frame.columns)
        self.assertIn("rate_change_6m", frame.columns)
        self.assertAlmostEqual(frame["yield_curve_slope"].iloc[-1], -0.3)
        self.assertAlmostEqual(frame["rate_change_6m"].iloc[-1], 0.7)


if __name__ == "__main__":
    unittest.main()
