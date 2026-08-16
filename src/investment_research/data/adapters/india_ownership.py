"""Normalized shareholding rows to OwnershipRiskOverlay."""

from __future__ import annotations

from datetime import datetime

from investment_research.analysis.ownership.signals import OwnershipRiskOverlay
from investment_research.data.store.repositories.company import CompanyRepository


class IndiaOwnershipAdapter:
    def __init__(self, repository: CompanyRepository | None = None) -> None:
        self.repository = repository or CompanyRepository()

    def overlay(self, ticker: str, *, known_by: datetime) -> OwnershipRiskOverlay:
        rows = self.repository.shareholding(ticker, known_by=known_by)
        by_period: dict[object, dict[str, object]] = {}
        for row in rows:
            by_period.setdefault(row.period_end, {}).setdefault(row.holder_class.strip().lower(), row)
        periods = sorted(by_period, reverse=True)
        latest = by_period.get(periods[0], {}) if periods else {}
        previous = by_period.get(periods[1], {}) if len(periods) > 1 else {}

        def row(group: dict[str, object], *names: str):
            for name in names:
                if name in group: return group[name]
            return None

        promoter = row(latest, "promoters", "promoter")
        previous_promoter = row(previous, "promoters", "promoter")
        pledge = row(latest, "promoter pledge", "promoter pledged", "pledged")
        previous_pledge = row(previous, "promoter pledge", "promoter pledged", "pledged")
        promoter_pct = getattr(promoter, "percentage", None)
        previous_pct = getattr(previous_promoter, "percentage", None)
        pledge_pct = getattr(pledge, "percentage", None)
        if pledge_pct is None:
            pledge_pct = getattr(promoter, "pledged_percentage", None)
        previous_pledge_pct = getattr(previous_pledge, "percentage", None)
        if previous_pledge_pct is None:
            previous_pledge_pct = getattr(previous_promoter, "pledged_percentage", None)
        available_at = getattr(promoter, "available_at", None) or getattr(pledge, "available_at", None)
        return OwnershipRiskOverlay(
            ticker=ticker.strip().upper(), decision_date=known_by.date().isoformat(),
            latest_as_of_date=periods[0].isoformat() if periods else None,
            latest_filing_date=available_at.date().isoformat() if available_at is not None else None,
            promoter_pct=promoter_pct,
            promoter_holding_change_qoq=(promoter_pct - previous_pct) if promoter_pct is not None and previous_pct is not None else None,
            promoter_pledge_pct=pledge_pct,
            promoter_pledge_change_qoq=(pledge_pct - previous_pledge_pct)
            if pledge_pct is not None and previous_pledge_pct is not None else None,
            diagnostics=() if rows else ("ownership: no normalized shareholding available by decision date",),
        )


__all__ = ["IndiaOwnershipAdapter"]
