"""India bar invariant checks and quarantine decisions."""

from __future__ import annotations

from collections.abc import Iterable

from investment_research.data.store.records import PriceBarRecord
from investment_research.data.store.repositories.operations import OperationsRepository


def audit_bar_records(
    records: Iterable[PriceBarRecord],
    *,
    operations: OperationsRepository,
) -> tuple[list[PriceBarRecord], int]:
    accepted: list[PriceBarRecord] = []
    quarantined = 0
    for item in records:
        try:
            accepted.append(item.validated())
        except ValueError as exc:
            quarantined += 1
            operations.record_quality(
                dataset="price_bars", invariant="ohlcv_invariants", severity="error",
                decision="quarantine", symbol=item.symbol,
                details={"bar_at": item.bar_at.isoformat(), "source": item.source, "error": str(exc)},
            )
    return accepted, quarantined


__all__ = ["audit_bar_records"]
