"""Point-in-time ownership features for experimental model panels.

The reader is typed against `contracts.ownership.OwnershipEvidenceReader`, not
against the concrete SQLite store. The store was already injected — only the
annotation named it — so the analysis layer was importing a database client to
spell a parameter type.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd

from investment_research.contracts.ownership import OwnershipEvidenceReader


OWNERSHIP_MODEL_FEATURES = (
    "ownership_promoter_pct",
    "ownership_promoter_holding_change_qoq",
    "ownership_promoter_pledge_pct",
    "ownership_promoter_pledge_change_qoq",
    "ownership_fii_pct",
    "ownership_fii_change_qoq",
    "ownership_dii_pct",
    "ownership_dii_change_qoq",
    "ownership_mf_pct",
    "ownership_mf_change_qoq",
    "ownership_public_pct",
    "ownership_institutional_pct",
    "ownership_institutional_change_qoq",
    "ownership_net_bulk_deal_flow_30d",
    "ownership_insider_net_buy_90d",
    "ownership_13f_shares_change_qoq",
    "ownership_13f_value_change_qoq",
    "ownership_evidence_available",
)

# Phase 6 deliberately shares an ownership *family* across markets without
# pretending the underlying disclosures are identical. Institutional levels
# and their point-in-time evidence flag are meaningful in both markets. The
# remaining fields stay in the market where the source disclosure exists.
COMMON_OWNERSHIP_MODEL_FEATURES = (
    "ownership_institutional_pct",
    "ownership_institutional_change_qoq",
    "ownership_evidence_available",
)

INDIA_OWNERSHIP_MODEL_FEATURES = (
    "ownership_promoter_pct",
    "ownership_promoter_holding_change_qoq",
    "ownership_promoter_pledge_pct",
    "ownership_promoter_pledge_change_qoq",
    "ownership_fii_pct",
    "ownership_fii_change_qoq",
    "ownership_dii_pct",
    "ownership_dii_change_qoq",
    "ownership_mf_pct",
    "ownership_mf_change_qoq",
    "ownership_public_pct",
    "ownership_net_bulk_deal_flow_30d",
)

US_OWNERSHIP_MODEL_FEATURES = (
    "ownership_insider_net_buy_90d",
    "ownership_13f_shares_change_qoq",
    "ownership_13f_value_change_qoq",
)


def _change(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None:
        return None
    return float(current - previous)


def _distinct_snapshots(history):
    distinct = []
    seen_periods: set[str] = set()
    for snapshot in history:
        if snapshot.as_of_date in seen_periods:
            continue
        distinct.append(snapshot)
        seen_periods.add(snapshot.as_of_date)
        if len(distinct) == 2:
            break
    return distinct


def _institutional_period_totals(holdings):
    by_period: dict[str, dict[str, float]] = {}
    # A 13F amendment receives a different filing/source id. Aggregate only the
    # newest visible version of each manager-position-quarter; otherwise an
    # amended filing would be double counted as extra institutional ownership.
    seen_positions: set[tuple[str, str, str]] = set()
    for holding in holdings:
        position_key = (holding.as_of_date, holding.manager_cik, holding.cusip)
        if position_key in seen_positions:
            continue
        seen_positions.add(position_key)
        totals = by_period.setdefault(holding.as_of_date, {"shares": 0.0, "value": 0.0})
        totals["shares"] += float(holding.shares)
        totals["value"] += float(holding.value_usd)
    periods = sorted(by_period, reverse=True)
    return [(period, by_period[period]) for period in periods[:2]], holdings


def build_ownership_model_features(
    store: OwnershipEvidenceReader,
    ticker: str,
    decision_date: str | date | datetime | pd.Timestamp,
) -> dict[str, Any]:
    """Return raw model inputs using only evidence public by ``decision_date``.

    Promoter holding change is intentionally left unsigned/untransformed. The
    proposal says its economic sign is unresolved; a walk-forward model may
    learn a sign, but the feature builder must not impose one.
    """

    evidence = store.point_in_time_evidence(ticker, decision_date)
    snapshots = _distinct_snapshots(evidence["snapshots"])
    latest = snapshots[0] if snapshots else None
    previous = snapshots[1] if len(snapshots) > 1 else None
    deals = evidence["deals"]
    insiders = [
        item
        for item in evidence["insiders"]
        if item.transaction_code.strip().upper() in {"P", "S"}
    ]
    institutional_periods, holdings = _institutional_period_totals(evidence["holdings"])

    latest_inst = institutional_periods[0][1] if institutional_periods else None
    previous_inst = institutional_periods[1][1] if len(institutional_periods) > 1 else None
    availability_dates = []
    availability_dates.extend(item.filing_date for item in snapshots)
    availability_dates.extend(item.trade_date for item in deals)
    availability_dates.extend(item.filing_date for item in insiders)
    availability_dates.extend(item.filing_date for item in holdings)

    evidence_available = bool(snapshots or deals or insiders or holdings)
    values: dict[str, Any] = {
        "ownership_promoter_pct": latest.promoter_pct if latest else None,
        "ownership_promoter_holding_change_qoq": _change(
            latest.promoter_pct if latest else None,
            previous.promoter_pct if previous else None,
        ),
        "ownership_promoter_pledge_pct": latest.promoter_pledged_pct if latest else None,
        "ownership_promoter_pledge_change_qoq": _change(
            latest.promoter_pledged_pct if latest else None,
            previous.promoter_pledged_pct if previous else None,
        ),
        "ownership_fii_pct": latest.fii_pct if latest else None,
        "ownership_fii_change_qoq": _change(
            latest.fii_pct if latest else None,
            previous.fii_pct if previous else None,
        ),
        "ownership_dii_pct": latest.dii_pct if latest else None,
        "ownership_dii_change_qoq": _change(
            latest.dii_pct if latest else None,
            previous.dii_pct if previous else None,
        ),
        "ownership_mf_pct": latest.mf_pct if latest else None,
        "ownership_mf_change_qoq": _change(
            latest.mf_pct if latest else None,
            previous.mf_pct if previous else None,
        ),
        "ownership_public_pct": latest.public_pct if latest else None,
        "ownership_institutional_pct": latest.institutional_pct if latest else None,
        "ownership_institutional_change_qoq": _change(
            latest.institutional_pct if latest else None,
            previous.institutional_pct if previous else None,
        ),
        "ownership_net_bulk_deal_flow_30d": (
            float(sum(item.signed_quantity for item in deals)) if deals else None
        ),
        "ownership_insider_net_buy_90d": (
            float(sum(item.signed_shares for item in insiders)) if insiders else None
        ),
        "ownership_13f_shares_change_qoq": _change(
            latest_inst["shares"] if latest_inst else None,
            previous_inst["shares"] if previous_inst else None,
        ),
        "ownership_13f_value_change_qoq": _change(
            latest_inst["value"] if latest_inst else None,
            previous_inst["value"] if previous_inst else None,
        ),
        "ownership_evidence_available": 1.0 if evidence_available else 0.0,
        "ownership_available_at": max(availability_dates) if availability_dates else None,
        "ownership_snapshot_as_of_date": latest.as_of_date if latest else None,
    }
    return values


def enrich_panel_with_ownership(
    frame: pd.DataFrame,
    store: OwnershipEvidenceReader,
    *,
    ticker_col: str = "ticker",
    decision_date_col: str = "rebalance_date",
) -> pd.DataFrame:
    """Attach PIT ownership features to every row of a model panel."""

    if ticker_col not in frame.columns or decision_date_col not in frame.columns:
        raise ValueError(f"Panel must contain {ticker_col!r} and {decision_date_col!r}")
    rows = []
    for row in frame.itertuples(index=False):
        payload = row._asdict()
        payload.update(
            build_ownership_model_features(
                store,
                str(payload[ticker_col]),
                payload[decision_date_col],
            )
        )
        rows.append(payload)
    enriched = pd.DataFrame(rows, index=frame.index)
    for feature in OWNERSHIP_MODEL_FEATURES:
        if feature not in enriched.columns:
            enriched[feature] = np.nan
        enriched[feature] = pd.to_numeric(enriched[feature], errors="coerce")
    return enriched
