"""Derive bounded runtime ownership overlays without turning them into model features."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime

from investment_research.contracts.ownership import OwnershipEvidenceReader


@dataclass(frozen=True)
class OwnershipRiskOverlay:
    ticker: str
    decision_date: str
    latest_as_of_date: str | None = None
    latest_filing_date: str | None = None
    promoter_pct: float | None = None
    promoter_holding_change_qoq: float | None = None
    promoter_pledge_pct: float | None = None
    promoter_pledge_change_qoq: float | None = None
    net_bulk_deal_flow_30d: float | None = None
    bulk_deal_count_30d: int = 0
    insider_net_buy_90d: float | None = None
    insider_transaction_count_90d: int = 0
    evidence_urls: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    @property
    def has_evidence(self) -> bool:
        return any(
            value is not None
            for value in (
                self.promoter_pct,
                self.promoter_holding_change_qoq,
                self.promoter_pledge_pct,
                self.net_bulk_deal_flow_30d,
                self.insider_net_buy_90d,
            )
        )

    def to_dict(self) -> dict:
        return asdict(self)


def _iso_date(value: str | date | datetime) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return datetime.fromisoformat(str(value)[:10]).date().isoformat()


def _change(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None:
        return None
    return float(current - previous)


def build_ownership_overlay(
    store: OwnershipEvidenceReader,
    ticker: str,
    decision_date: str | date | datetime,
) -> OwnershipRiskOverlay:
    """Build an as-of overlay using filing dates as the availability gate."""

    history = store.ownership_history(ticker, decision_date, limit=2)
    latest = history[0] if history else None
    previous = history[1] if len(history) > 1 else None
    deals = store.recent_deals(ticker, decision_date, lookback_days=30)
    insiders = store.recent_insider_transactions(ticker, decision_date, lookback_days=90)

    deal_flow = sum(event.signed_quantity for event in deals) if deals else None
    directional_insiders = [
        event for event in insiders if event.transaction_code.strip().upper() in {"P", "S"}
    ]
    insider_flow = (
        sum(event.signed_shares for event in directional_insiders)
        if directional_insiders
        else None
    )
    urls = {
        item.source_document_url
        for item in [*history, *deals, *insiders]
        if item.source_document_url
    }
    diagnostics: list[str] = []
    if latest is None:
        diagnostics.append("ownership: no filed ownership snapshot available by decision date")
    if not deals:
        diagnostics.append("ownership: no bulk/block deals in trailing 30 days")
    if not insiders:
        diagnostics.append("ownership: no filed insider transactions in trailing 90 days")

    return OwnershipRiskOverlay(
        ticker=ticker.strip().upper(),
        decision_date=_iso_date(decision_date),
        latest_as_of_date=latest.as_of_date if latest else None,
        latest_filing_date=latest.filing_date if latest else None,
        promoter_pct=latest.promoter_pct if latest else None,
        promoter_holding_change_qoq=_change(
            latest.promoter_pct if latest else None,
            previous.promoter_pct if previous else None,
        ),
        promoter_pledge_pct=latest.promoter_pledged_pct if latest else None,
        promoter_pledge_change_qoq=_change(
            latest.promoter_pledged_pct if latest else None,
            previous.promoter_pledged_pct if previous else None,
        ),
        net_bulk_deal_flow_30d=float(deal_flow) if deal_flow is not None else None,
        bulk_deal_count_30d=len(deals),
        insider_net_buy_90d=float(insider_flow) if insider_flow is not None else None,
        insider_transaction_count_90d=len(directional_insiders),
        evidence_urls=tuple(sorted(urls)),
        diagnostics=tuple(diagnostics),
    )
