"""Sector peer universe used to make live LambdaMART features valid.

Forty-two of the seventy-three US LambdaMART features are sector-relative
percentiles and z-scores. ``add_sector_relative_features`` leaves any
rebalance-date/market/sector group with fewer than ``MIN_SECTOR_RELATIVE_PEERS``
members as NaN, so a live run over a handful of user-selected tickers populates
roughly a third of the contract and the model scores on mostly-missing input.

Training avoided this by computing sector-relative features across the full
rebalance query. This module reproduces that at request time: a scheduled
refresh keeps snapshots for the peer universe warm in the SQLite store, and the
live path unions those peers with the user's freshly fetched tickers before
building features.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Sequence

from investment_research.agents.fundamental.lambdamart_feature_contract import (
    get_market_contract_config,
    normalize_contract_market,
)
from investment_research.data.fundamental.schemas import FundamentalSnapshot
from investment_research.data.fundamental.store import SnapshotStore
from investment_research.data.fundamental.ticker_maintenance import normalize_us_ticker_universe


# Peer snapshots older than this are treated as unusable context. Fundamentals
# move slowly, but a stale peer distorts the percentile the user's ticker lands
# on, which is the whole point of fetching peers.
DEFAULT_PEER_SNAPSHOT_MAX_AGE_DAYS = 45

FALLBACK_US_PEER_TICKERS = (
    "AAPL", "MSFT", "GOOGL", "AMZN", "META", "NVDA", "TSLA", "BRK-B",
    "JPM", "JNJ", "V", "PG", "HD", "MA", "UNH", "DIS", "ADBE",
    "NFLX", "CMCSA", "PEP", "KO", "INTC", "CSCO", "VZ", "ABT", "PFE",
    "MRK", "T", "XOM", "CVX", "WMT", "CRM", "ACN", "AVGO", "TXN",
    "QCOM", "HON", "PM", "LLY", "COST", "MCD", "NEE", "DHR", "BMY",
    "AMGN", "IBM", "ORCL", "CAT", "GS", "MS", "BAC", "WFC", "C",
)


class PeerUniverseUnsupported(RuntimeError):
    """Raised when a market has no snapshot-derived peer universe."""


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


def peer_universe_for_market(market: str | None = "US") -> list[str]:
    """Return the peer tickers whose snapshots give sectors enough members.

    Raises ``PeerUniverseUnsupported`` for markets whose contract cannot be
    derived from fundamental snapshots at all — there is no peer set that would
    make a snapshot-built frame valid for them.
    """
    config = get_market_contract_config(market)
    if not config.snapshot_derivable:
        raise PeerUniverseUnsupported(
            f"{config.market} scores from a price/technical contract, so it has no "
            "snapshot-derived peer universe. Use a prepared price panel instead."
        )

    try:
        from investment_research.data.fundamental.datasetBuilder import US_TICKERS
    except Exception:
        return list(FALLBACK_US_PEER_TICKERS)

    update = normalize_us_ticker_universe(list(US_TICKERS))
    return list(update.normalized_tickers) or list(FALLBACK_US_PEER_TICKERS)


def _parse_as_of(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _is_fresh(snapshot: FundamentalSnapshot, max_age_days: int | None, today: date) -> bool:
    if max_age_days is None:
        return True
    as_of = _parse_as_of(snapshot.as_of_date)
    if as_of is None:
        return False
    return (today - as_of) <= timedelta(days=max_age_days)


def load_cached_peer_snapshots(
    *,
    market: str | None = "US",
    db_path: str | Path,
    exclude_tickers: Iterable[str] = (),
    max_age_days: int | None = DEFAULT_PEER_SNAPSHOT_MAX_AGE_DAYS,
    peer_tickers: Sequence[str] | None = None,
    today: date | None = None,
    as_of_date: str | None = None,
) -> list[FundamentalSnapshot]:
    """Read warm peer snapshots from the SQLite store, skipping stale rows.

    This never fetches. A cold store simply yields fewer peers, which the caller
    detects through feature coverage rather than through an exception.
    """
    universe = list(peer_tickers) if peer_tickers is not None else peer_universe_for_market(market)
    excluded = {str(ticker).strip().upper() for ticker in exclude_tickers}
    candidates = [ticker for ticker in universe if ticker.strip().upper() not in excluded]
    if not candidates:
        return []

    store = SnapshotStore(str(db_path))
    reference_day = today or _parse_as_of(as_of_date) or date.today()
    return [
        snapshot
        for snapshot in store.load_latest_snapshots(candidates, known_by=as_of_date)
        if _is_fresh(snapshot, max_age_days, reference_day)
    ]


def load_cached_market_snapshots(
    *,
    market: str | None,
    db_path: str | Path,
    exclude_tickers: Iterable[str] = (),
    max_age_days: int | None = DEFAULT_PEER_SNAPSHOT_MAX_AGE_DAYS,
    today: date | None = None,
    as_of_date: str | None = None,
) -> list[FundamentalSnapshot]:
    """Load every fresh cached snapshot for deterministic peer scoring.

    Unlike ``load_cached_peer_snapshots``, this is not tied to whether a
    LambdaMART contract is snapshot-derivable. India still benefits from a
    stable fundamental comparison universe even though its saved model uses a
    price/technical feature contract.
    """

    normalized_market = normalize_contract_market(market)
    excluded = {str(ticker).strip().upper() for ticker in exclude_tickers}
    reference_day = today or _parse_as_of(as_of_date) or date.today()
    store = SnapshotStore(str(db_path))
    return [
        snapshot
        for snapshot in store.load_latest_snapshots(known_by=as_of_date)
        if normalize_contract_market(snapshot.market) == normalized_market
        and str(snapshot.ticker).strip().upper() not in excluded
        and _is_fresh(snapshot, max_age_days, reference_day)
    ]


def merge_snapshot_universe(
    primary: Sequence[FundamentalSnapshot],
    peers: Sequence[FundamentalSnapshot],
) -> list[FundamentalSnapshot]:
    """Union requested snapshots with peers, keeping the requested copy on collision.

    The requested tickers were fetched live this run; the peer copy is whatever
    the last refresh left in the store. When both exist, the fresher one wins.
    """
    merged = list(primary)
    seen = {str(snapshot.ticker).strip().upper() for snapshot in merged}
    for snapshot in peers:
        key = str(snapshot.ticker).strip().upper()
        if key not in seen:
            merged.append(snapshot)
            seen.add(key)
    return merged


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
        from investment_research.data.fundamental.fetcher import FundamentalIngestionService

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


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Refresh the sector peer universe that live LambdaMART scoring depends on."
    )
    parser.add_argument("--market", default="US", help="Market whose peer universe should be refreshed.")
    parser.add_argument("--db-path", default=None, help="SQLite snapshot cache. Defaults to the live runner cache.")
    parser.add_argument("--limit", type=int, default=None, help="Optional cap on tickers refreshed this run.")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    db_path = args.db_path
    if not db_path:
        from investment_research.orchestration.live_runner import DEFAULT_DB_PATH

        db_path = DEFAULT_DB_PATH
    result = refresh_peer_snapshots(market=args.market, db_path=db_path, limit=args.limit)
    print(json.dumps(result.to_dict(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
