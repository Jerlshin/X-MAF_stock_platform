"""Assemble the point-in-time ownership overlay handed to the graph.

Read-only by construction. Ownership is not a graph node: the overlay is built
before the graph runs and consumed by the combiner and the report, so scoring
never performs a retrieval of its own. Writing ownership evidence is
`data/ingestion/ownership_refresh.py`, deliberately a different module.

Source precedence is fixed and fail-closed: the canonical India store first,
then the Gen-1 ownership store, then an authorised operator-imported Screener
file only when nothing has been filed. A ticker with no evidence gets an
`unavailable:` status, never a zero.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from investment_research.analysis.ownership.signals import build_ownership_overlay
from investment_research.data.imports.store import (
    DEFAULT_SCREENER_IMPORT_DB_PATH,
    ScreenerImportStore,
    apply_imported_shareholding,
)
from investment_research.data.ownership.store import OwnershipStore
from investment_research.platform.settings.runtime import DEFAULT_OWNERSHIP_DB_PATH
from investment_research.platform.time import known_by_datetime


def load_ownership_overlays(
    tickers: list[str],
    *,
    as_of_date: str,
    db_path: str | Path = DEFAULT_OWNERSHIP_DB_PATH,
    screener_import_db_path: str | Path = DEFAULT_SCREENER_IMPORT_DB_PATH,
    market: str = "US",
) -> tuple[dict[str, Any], dict[str, str]]:
    """Load filed ownership evidence without performing network retrieval in scoring."""

    store = OwnershipStore(db_path)
    overlays: dict[str, Any] = {}
    status: dict[str, str] = {}
    import_store = (
        ScreenerImportStore(screener_import_db_path)
        if Path(screener_import_db_path).exists()
        else None
    )
    for ticker in tickers:
        if str(market).strip().upper() == "INDIA":
            try:
                from investment_research.data.projection.india.india_ownership import IndiaOwnershipAdapter

                repository_overlay = IndiaOwnershipAdapter().overlay(
                    ticker, known_by=known_by_datetime(as_of_date)
                )
                if repository_overlay.has_evidence:
                    overlays[ticker] = repository_overlay
                    status[ticker] = "loaded:india_store"
                    continue
            except Exception:
                pass
        overlay = build_ownership_overlay(store, ticker, as_of_date)
        used_import = False
        if import_store is not None and overlay.latest_filing_date is None:
            imported = import_store.latest_shareholding(ticker, as_of_date)
            if imported is not None:
                overlay = apply_imported_shareholding(overlay, imported)
                used_import = overlay.latest_filing_date == imported.imported_at.date().isoformat()
        if overlay.has_evidence:
            overlays[ticker] = overlay
            source_prefix = "loaded:screener_import_fallback," if used_import else "loaded:"
            status[ticker] = (
                f"{source_prefix}snapshot={'yes' if overlay.latest_filing_date else 'no'},"
                f"bulk_block_30d={overlay.bulk_deal_count_30d},"
                f"insider_90d={overlay.insider_transaction_count_90d}"
            )
        else:
            status[ticker] = f"unavailable:no_filed_or_recent_evidence_by_{as_of_date}"
    return overlays, status
