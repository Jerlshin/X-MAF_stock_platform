"""Field-level source precedence in the India bhavcopy finalize stage.

Section 7.4 of the India ingestion plan ranks the official NSE bhavcopy above the
derived ``sec_bhavdata`` product for traded prices, while ``sec_bhavdata`` is the
only source publishing delivery figures. The finalize stage previously chose one
whole row per ``(symbol, date)`` and always preferred ``sec_bhavdata``, which
discarded every official OHLC value. These tests pin the merged behaviour.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from investment_research.data.ingestion.bhavcopy.build_price_store import (
    DELIVERY_SOURCE_RANK,
    OHLC_SOURCE_RANK,
    SHARD_COLS,
    stage_finalize,
)


def _row(
    symbol: str,
    date: str,
    source: str,
    *,
    close: float,
    open_: float | None = None,
    volume: float | None = 1_000.0,
    delivery_qty: float | None = None,
    delivery_pct: float | None = None,
) -> dict:
    opening = close if open_ is None else open_
    return {
        "date": pd.Timestamp(date),
        "symbol": symbol,
        "isin": "INE000A01001",
        "open": opening,
        "high": close * 1.01,
        "low": close * 0.99,
        "close": close,
        "prev_close": close,
        "volume": volume,
        "turnover": None if volume is None else volume * close,
        "delivery_qty": delivery_qty,
        "delivery_pct": delivery_pct,
        "source": source,
    }


def _finalize(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)[SHARD_COLS]
    with TemporaryDirectory() as tmp:
        shard_dir = Path(tmp) / "_shards"
        out_dir = Path(tmp) / "out"
        shard_dir.mkdir(parents=True)
        out_dir.mkdir(parents=True)
        frame.to_parquet(shard_dir / "shard_0000.parquet", index=False)
        stage_finalize(shard_dir=shard_dir, out_dir=out_dir)
        return pd.read_parquet(out_dir / "bhavcopy_prices.parquet")


class SourcePrecedenceTests(unittest.TestCase):
    def test_official_bhavcopy_supplies_ohlc_and_sec_bhavdata_supplies_delivery(self) -> None:
        """The two sources contribute different field groups for the same session."""

        result = _finalize(
            [
                _row("ACME", "2024-07-08", "sec_bhavdata", close=101.0, delivery_qty=500.0, delivery_pct=50.0),
                _row("ACME", "2024-07-08", "nse_udiff_bhavcopy", close=100.0),
            ]
        )

        self.assertEqual(len(result), 1)
        row = result.iloc[0]
        self.assertAlmostEqual(float(row["close"]), 100.0, places=4)
        self.assertEqual(row["source"], "nse_udiff_bhavcopy")
        self.assertAlmostEqual(float(row["delivery_qty"]), 500.0, places=4)
        self.assertAlmostEqual(float(row["delivery_pct"]), 50.0, places=4)

    def test_legacy_bhavcopy_also_outranks_sec_bhavdata_for_prices(self) -> None:
        result = _finalize(
            [
                _row("ACME", "2019-07-08", "sec_bhavdata", close=55.0, delivery_qty=10.0, delivery_pct=5.0),
                _row("ACME", "2019-07-08", "nse_legacy_bhavcopy", close=54.0),
            ]
        )

        row = result.iloc[0]
        self.assertAlmostEqual(float(row["close"]), 54.0, places=4)
        self.assertEqual(row["source"], "nse_legacy_bhavcopy")
        self.assertAlmostEqual(float(row["delivery_qty"]), 10.0, places=4)

    def test_sec_bhavdata_alone_still_produces_a_complete_row(self) -> None:
        """Sessions with no official file must not regress to an empty bar."""

        result = _finalize(
            [_row("SOLO", "2024-07-09", "sec_bhavdata", close=42.0, delivery_qty=7.0, delivery_pct=17.5)]
        )

        row = result.iloc[0]
        self.assertAlmostEqual(float(row["close"]), 42.0, places=4)
        self.assertEqual(row["source"], "sec_bhavdata")
        self.assertAlmostEqual(float(row["delivery_qty"]), 7.0, places=4)

    def test_higher_ranked_source_missing_a_group_does_not_blank_it(self) -> None:
        """A null field in the winning source must not erase a populated lower-ranked one."""

        result = _finalize(
            [
                _row("ACME", "2024-07-08", "sec_bhavdata", close=101.0, volume=900.0, delivery_qty=5.0, delivery_pct=1.0),
                _row("ACME", "2024-07-08", "nse_udiff_bhavcopy", close=100.0, volume=None),
            ]
        )

        row = result.iloc[0]
        self.assertAlmostEqual(float(row["close"]), 100.0, places=4)
        self.assertAlmostEqual(float(row["volume"]), 900.0, places=4)

    def test_unknown_sources_rank_below_every_known_source(self) -> None:
        result = _finalize(
            [
                _row("ACME", "2024-07-08", "mystery_feed", close=999.0),
                _row("ACME", "2024-07-08", "sec_bhavdata", close=101.0, delivery_qty=5.0, delivery_pct=1.0),
            ]
        )

        self.assertAlmostEqual(float(result.iloc[0]["close"]), 101.0, places=4)

    def test_rank_tables_agree_with_plan_section_7_4(self) -> None:
        self.assertGreater(OHLC_SOURCE_RANK["nse_udiff_bhavcopy"], OHLC_SOURCE_RANK["sec_bhavdata"])
        self.assertGreater(OHLC_SOURCE_RANK["nse_legacy_bhavcopy"], OHLC_SOURCE_RANK["sec_bhavdata"])
        self.assertGreater(OHLC_SOURCE_RANK["sec_bhavdata"], OHLC_SOURCE_RANK["yfinance"])
        self.assertGreater(DELIVERY_SOURCE_RANK["sec_bhavdata"], DELIVERY_SOURCE_RANK["nse_udiff_bhavcopy"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
