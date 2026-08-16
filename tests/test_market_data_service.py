import tempfile
import unittest
from pathlib import Path

import pandas as pd

from investment_research.data.acquisition.us.market_data import (
    MarketDataService,
    fetch_fred_macro_frame,
    read_rbi_macro_frame,
    regime_symbols_for_market,
)


def price_frame(start="2024-01-01", periods=10):
    index = pd.date_range(start, periods=periods, freq="B")
    return pd.DataFrame(
        {
            "Open": range(100, 100 + periods),
            "High": range(101, 101 + periods),
            "Low": range(99, 99 + periods),
            "Close": range(100, 100 + periods),
            "Volume": range(1_000, 1_000 + periods),
        },
        index=index,
    )


class FakeYFinanceClient:
    def __init__(self, frames=None, raises=False):
        self.frames = frames or {}
        self.raises = raises
        self.calls = []

    def download(self, symbol, start, end, progress=False, auto_adjust=False):
        self.calls.append(
            {
                "symbol": symbol,
                "start": start,
                "end": end,
                "progress": progress,
                "auto_adjust": auto_adjust,
            }
        )
        if self.raises:
            raise RuntimeError("download failed")
        return self.frames.get(symbol, pd.DataFrame()).copy()


class FakeFMPPriceClient:
    def __init__(self, frame):
        self.frame = frame
        self.calls = []

    def price_history_frame(self, symbol, start, end):
        self.calls.append((symbol, start, end))
        return self.frame.copy()


class MarketDataServiceTests(unittest.TestCase):
    def test_price_cache_hit_avoids_second_download(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            client = FakeYFinanceClient({"SPY": price_frame()})
            service = MarketDataService(cache_dir=tmpdir, yfinance_client=client)

            first = service.fetch_price_history("SPY", "2024-01-01", "2024-02-01")
            second = service.fetch_price_history("SPY", "2024-01-01", "2024-02-01")

            self.assertFalse(first.empty)
            self.assertFalse(second.empty)
            self.assertEqual(len(client.calls), 1)
            self.assertEqual(service.last_source_status["price:SPY"], "cache")
            self.assertTrue(list(Path(tmpdir).glob("yfinance_SPY_*.parquet")))

    def test_price_download_failure_returns_empty_frame_and_status(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            service = MarketDataService(cache_dir=tmpdir, yfinance_client=FakeYFinanceClient(raises=True))

            frame = service.fetch_price_history("SPY", "2024-01-01", "2024-02-01")

            self.assertTrue(frame.empty)
            self.assertEqual(service.last_source_status["price:SPY"], "error")

    def test_price_download_failure_uses_fmp_fallback_and_separate_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fallback = FakeFMPPriceClient(price_frame())
            service = MarketDataService(
                cache_dir=tmpdir,
                yfinance_client=FakeYFinanceClient(raises=True),
                fmp_client=fallback,
            )

            frame = service.fetch_price_history(
                "RELIANCE.NS",
                "2024-01-01",
                "2024-02-01",
            )

            self.assertFalse(frame.empty)
            self.assertEqual(
                service.last_source_status["price:RELIANCE.NS"],
                "fmp_fallback",
            )
            self.assertEqual(len(fallback.calls), 1)
            self.assertTrue(list(Path(tmpdir).glob("fmp_RELIANCE.NS_*.parquet")))

    def test_yfinance_multiindex_frame_is_normalized(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            index = pd.date_range("2024-01-01", periods=3, freq="B")
            columns = pd.MultiIndex.from_product([["Open", "High", "Low", "Close"], ["SPY"]])
            raw = pd.DataFrame(
                [
                    [100.0, 101.0, 99.0, 100.5],
                    [101.0, 102.0, 100.0, 101.5],
                    [102.0, 103.0, 101.0, 102.5],
                ],
                index=index,
                columns=columns,
            )
            service = MarketDataService(cache_dir=tmpdir, yfinance_client=FakeYFinanceClient({"SPY": raw}))

            frame = service.fetch_price_history("SPY", "2024-01-01", "2024-02-01")

            self.assertEqual(list(frame.columns), ["Open", "High", "Low", "Close"])
            self.assertAlmostEqual(frame["Close"].iloc[-1], 102.5)

    def test_fred_cache_hit_avoids_second_csv_read(self):
        calls = []

        def fake_read_csv(url):
            calls.append(url)
            return pd.DataFrame(
                {
                    "observation_date": ["2024-01-31", "2024-02-29"],
                    "DGS10": [4.0, 4.1],
                }
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            service = MarketDataService(cache_dir=tmpdir, read_csv=fake_read_csv)

            first = service.fetch_fred_series("DGS10", "2024-01-01", "2024-03-01")
            second = service.fetch_fred_series("DGS10", "2024-01-01", "2024-03-01")

            self.assertEqual(len(calls), 1)
            self.assertEqual(len(first), 2)
            self.assertEqual(len(second), 2)
            self.assertEqual(service.last_source_status["fred:DGS10"], "cache")

    def test_malformed_fred_payload_returns_empty_series(self):
        def fake_read_csv(_url):
            return pd.DataFrame({"date": ["2024-01-31"], "value": [4.0]})

        with tempfile.TemporaryDirectory() as tmpdir:
            service = MarketDataService(cache_dir=tmpdir, read_csv=fake_read_csv)

            series = service.fetch_fred_series("DGS10", "2024-01-01", "2024-03-01")

            self.assertTrue(series.empty)
            self.assertEqual(service.last_source_status["fred:DGS10"], "empty")

    def test_get_regime_inputs_returns_frames_and_source_status(self):
        def fake_read_csv(url):
            series_id = url.split("id=")[-1]
            values = {
                "DGS10": [4.0, 4.1, 4.2, 4.3, 4.4, 4.5, 4.6],
                "DGS2": [3.8, 3.9, 4.0, 4.1, 4.1, 4.1, 4.1],
                "FEDFUNDS": [5.0, 5.0, 5.0, 5.0, 5.1, 5.2, 5.3],
            }
            return pd.DataFrame(
                {
                    "observation_date": pd.date_range("2024-01-31", periods=7, freq="ME"),
                    series_id: values[series_id],
                }
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            client = FakeYFinanceClient({"SPY": price_frame(periods=220), "^VIX": price_frame(periods=220)})
            service = MarketDataService(cache_dir=tmpdir, yfinance_client=client, read_csv=fake_read_csv)

            market_data = service.get_regime_inputs("2024-08-01", include_macro=True)

            self.assertFalse(market_data.price_frame.empty)
            self.assertFalse(market_data.vix_frame.empty)
            self.assertIsNotNone(market_data.macro_frame)
            self.assertIn("yield_curve_slope", market_data.macro_frame.columns)
            self.assertEqual(market_data.source_status["price:SPY"], "fetched")
            self.assertEqual(market_data.source_status["fred:DGS10"], "fetched")

    def test_india_regime_uses_nifty_india_vix_and_never_fred(self):
        def reject_fred(_url):
            raise AssertionError("India regime must not request FRED data")

        with tempfile.TemporaryDirectory() as tmpdir:
            client = FakeYFinanceClient(
                {
                    "^NSEI": price_frame(periods=220),
                    "^INDIAVIX": price_frame(periods=220),
                }
            )
            service = MarketDataService(
                cache_dir=tmpdir,
                yfinance_client=client,
                read_csv=reject_fred,
            )

            market_data = service.get_regime_inputs(
                "2024-08-01",
                market="INDIA",
                include_macro=True,
            )

            self.assertEqual([call["symbol"] for call in client.calls], ["^NSEI", "^INDIAVIX"])
            self.assertFalse(market_data.price_frame.empty)
            self.assertFalse(market_data.vix_frame.empty)
            self.assertTrue(market_data.macro_frame.empty)
            self.assertIn("configure_INVESTMENT_RESEARCH_INDIA_MACRO_PATH", market_data.source_status["rbi:policy_rates"])
            self.assertFalse(any(key.startswith("fred:") for key in market_data.source_status))

    def test_rbi_export_builds_rate_change_and_curve_slope(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "rbi_rates.csv"
            pd.DataFrame(
                {
                    "date": pd.date_range("2024-01-31", periods=7, freq="ME"),
                    "repo_rate": [6.5, 6.5, 6.5, 6.5, 6.25, 6.25, 6.0],
                    "ten_year_yield": [7.2, 7.1, 7.0, 7.0, 6.9, 6.9, 6.8],
                    "two_year_yield": [7.0, 6.9, 6.8, 6.8, 6.7, 6.7, 6.6],
                }
            ).to_csv(path, index=False)

            frame = read_rbi_macro_frame(path, "2024-01-01", "2024-08-01")

            self.assertAlmostEqual(frame["rate_change_6m"].iloc[-1], -0.5)
            self.assertAlmostEqual(frame["yield_curve_slope"].iloc[-1], 0.2)

    def test_market_regime_symbols_are_explicit(self):
        self.assertEqual(regime_symbols_for_market("INDIA")["benchmark"], "^NSEI")
        self.assertEqual(regime_symbols_for_market("INDIA")["volatility"], "^INDIAVIX")

    def test_standalone_fred_macro_frame_preserves_six_month_rate_change(self):
        dates = pd.date_range("2024-01-31", periods=7, freq="ME")

        def fake_read_csv(url):
            series_id = url.split("id=")[-1]
            payload = {
                "DGS10": [4.0, 4.1, 4.2, 4.3, 4.4, 4.5, 4.6],
                "DGS2": [3.8, 3.9, 4.0, 4.1, 4.1, 4.1, 4.1],
                "FEDFUNDS": [5.0, 5.0, 5.0, 5.0, 5.1, 5.2, 5.3],
            }
            return pd.DataFrame({"observation_date": dates, series_id: payload[series_id]})

        frame = fetch_fred_macro_frame("2024-01-01", "2024-08-01", read_csv=fake_read_csv)

        self.assertAlmostEqual(frame["yield_curve_slope"].iloc[-1], 0.5)
        self.assertAlmostEqual(frame["rate_change_6m"].iloc[-1], 0.3)


if __name__ == "__main__":
    unittest.main()
