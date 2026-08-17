"""Refresh the sector peer universe that live LambdaMART scoring depends on.

A peer refresh *writes*: `refresh_peer_snapshots` calls a provider through the
fundamental ingestion service, and `materialize_india_peer_snapshots` projects
canonical India records into the warm snapshot cache. Both belong beside
`ownership_refresh.py` for the same reason that one does — a function that opens
a provider connection or saves a row is ingestion, whatever it is refreshing.

They lived in `analysis/fundamental/peer_universe.py`, which meant the analysis
layer owned a database writer, a provider caller, and an argparse CLI, and the
ingestion scheduler had to reach *up* into analysis with a function-local import
to run its own job.

What stayed in `analysis/fundamental/peer_universe.py` is the domain half the
scoring path reads: which tickers form a market's peer universe, whether a
cached peer is fresh enough to compare against, how requested tickers merge with
peers, and the coverage/peer-quality gates. This module imports those.

The `main()` that used to sit at the bottom of `peer_universe.py` is gone rather
than moved. `investment-research-india-ops peer-refresh` — the entry point the
README and the India runbook document — already performs this job, and it
refuses a live refresh for any decision boundary other than today. The
unregistered duplicate carried no such guard, so keeping both meant keeping an
undocumented way around an operational safety rule.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Sequence

from investment_research.analysis.fundamental.feature_contract import (
    normalize_contract_market,
)
from investment_research.analysis.fundamental.peer_universe import (
    DEFAULT_INDIA_MEMBERSHIP_PATH,
    IndiaPeerCoverageReport,
    _coverage_report,
    _india_membership_context,
    peer_universe_for_market,
)
from investment_research.data.snapshots.store import SnapshotStore


@dataclass(frozen=True)
class PeerRefreshResult:
    """Outcome of a scheduled peer-universe refresh."""

    market: str
    requested: int
    refreshed: int
    failed: int
    errors: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "market": self.market,
            "requested": self.requested,
            "refreshed": self.refreshed,
            "failed": self.failed,
            "errors": self.errors,
        }


def refresh_peer_snapshots(
    *,
    market: str | None = "US",
    db_path: str | Path,
    peer_tickers: Sequence[str] | None = None,
    ingestion_service=None,
    limit: int | None = None,
) -> PeerRefreshResult:
    """Fetch and store snapshots for the peer universe. Intended for a scheduled job.

    Failures are recorded per ticker rather than raised: a peer universe that is
    90% warm is still far better than none, and the live path measures what it
    actually got through feature coverage.
    """
    normalized_market = normalize_contract_market(market)
    universe = list(peer_tickers) if peer_tickers is not None else peer_universe_for_market(normalized_market)
    if limit is not None:
        universe = universe[:limit]

    if ingestion_service is None:
        from investment_research.data.snapshots.fetcher import FundamentalIngestionService

        ingestion_service = FundamentalIngestionService(store=SnapshotStore(str(db_path)))

    refreshed = 0
    errors: dict[str, str] = {}
    for ticker in universe:
        try:
            ingestion_service.fetch_snapshot(ticker, market=normalized_market)
            refreshed += 1
        except Exception as exc:
            errors[ticker] = " ".join(str(exc).split())[:160]

    return PeerRefreshResult(
        market=normalized_market,
        requested=len(universe),
        refreshed=refreshed,
        failed=len(errors),
        errors=errors,
    )


def materialize_india_peer_snapshots(
    *,
    db_path: str | Path,
    as_of_date: str,
    tickers: Sequence[str] | None = None,
    membership_path: str | Path = DEFAULT_INDIA_MEMBERSHIP_PATH,
    adapter=None,
    snapshot_store: SnapshotStore | None = None,
) -> IndiaPeerCoverageReport:
    """Project normalized India records into the warm snapshot peer cache.

    This function is read-only with respect to providers and is intended for a
    scheduled post-close job. The on-demand report path only reads its output.
    """

    membership_context = _india_membership_context(
        membership_path,
        as_of_date=as_of_date,
    )
    universe = sorted(
        {str(ticker).strip().upper() for ticker in tickers if str(ticker).strip()}
    ) if tickers is not None else list(membership_context)
    boundary_date = date.fromisoformat(str(as_of_date)[:10])
    boundary = datetime.combine(boundary_date, time.max, tzinfo=timezone.utc)
    if adapter is None:
        from investment_research.data.projection.india.india_fundamental import IndiaFundamentalAdapter

        adapter = IndiaFundamentalAdapter(
            allow_current_symbol_metadata=boundary_date == date.today()
        )
    snapshots = adapter.snapshots(list(universe), known_by=boundary)
    store = snapshot_store or SnapshotStore(str(db_path))
    for snapshot in snapshots:
        membership_sector = membership_context.get(str(snapshot.ticker).strip().upper())
        if membership_sector and str(snapshot.sector or "").strip().upper() in {
            "",
            "UNKNOWN",
            "UNCLASSIFIED",
            "SECTOR NOT CLASSIFIED",
        }:
            snapshot.sector = membership_sector
            snapshot.source_freshness = {
                **dict(snapshot.source_freshness or {}),
                "sector_source": "pit_membership",
                "sector_classified": True,
            }
            snapshot.field_provenance = {
                **dict(snapshot.field_provenance or {}),
                "sector": {
                    "source": "pit_membership",
                    "raw_value": membership_sector,
                    "available_at": str(as_of_date)[:10],
                },
            }
        store.save_snapshot(snapshot)
    return _coverage_report(
        universe,
        snapshots,
        as_of_date=as_of_date,
        sector_by_ticker=membership_context,
    )
