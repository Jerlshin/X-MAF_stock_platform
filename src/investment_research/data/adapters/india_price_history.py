"""PIT-safe India price history frames backed by the normalized repository."""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from investment_research.data.store.base import ensure_utc
from investment_research.data.store.repositories.prices import PriceRepository


class PartialAdjustedPriceHistoryError(ValueError):
    """Raised when adjusted closes cover only part of the requested history."""


class IndiaPriceHistoryAdapter:
    """Expose normalized stored bars through the live-feature loader contract."""

    def __init__(self, repository: PriceRepository | None = None) -> None:
        self.repository = repository or PriceRepository()

    def history(
        self,
        ticker: str,
        start: str | datetime | pd.Timestamp,
        end: str | datetime | pd.Timestamp,
        *,
        known_by: datetime,
    ) -> pd.DataFrame:
        boundary = ensure_utc(known_by)
        start_at = ensure_utc(pd.Timestamp(start).to_pydatetime())
        end_at = min(ensure_utc(pd.Timestamp(end).to_pydatetime()), boundary)
        rows = self.repository.bars(
            [ticker],
            "1d",
            start_at,
            end_at,
            as_of=boundary,
        )

        sources = sorted({row.source for row in rows})
        source_label = "india_price_repository"
        if sources:
            source_label += ":" + ",".join(sources)
        if not rows:
            empty = pd.DataFrame(
                columns=[
                    "Open", "High", "Low", "Close", "Adj Close", "Volume",
                    "Delivery Quantity", "Delivery Percentage",
                ]
            )
            empty.attrs["price_source"] = source_label
            return empty

        adjusted_count = sum(row.adjusted_close is not None for row in rows)
        if adjusted_count not in {0, len(rows)}:
            raise PartialAdjustedPriceHistoryError(
                f"{ticker} has partial adjusted-close coverage "
                f"({adjusted_count}/{len(rows)} rows)"
            )

        index = pd.to_datetime([row.bar_at for row in rows], utc=True).tz_convert(None)
        frame = pd.DataFrame(
            {
                "Open": [row.open for row in rows],
                "High": [row.high for row in rows],
                "Low": [row.low for row in rows],
                "Close": [row.close for row in rows],
                "Adj Close": [row.adjusted_close for row in rows],
                "Volume": [row.volume for row in rows],
                "Delivery Quantity": [row.delivery_quantity for row in rows],
                "Delivery Percentage": [row.delivery_percent for row in rows],
            },
            index=index,
        )
        frame.attrs["price_source"] = source_label
        frame.attrs["quality_flags"] = sorted({flag for row in rows for flag in row.quality_flags})
        frame.attrs["adjustment_coverage"] = "complete" if adjusted_count else "unadjusted"
        return frame


__all__ = ["IndiaPriceHistoryAdapter", "PartialAdjustedPriceHistoryError"]
