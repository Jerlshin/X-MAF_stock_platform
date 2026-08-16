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
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from investment_research.agents.fundamental.lambdamart_feature_contract import (
    get_market_contract_config,
    normalize_contract_market,
)
from investment_research.contracts.fundamentals import FundamentalSnapshot
from investment_research.data.fundamental.store import SnapshotStore
from investment_research.data.fundamental.ticker_maintenance import normalize_us_ticker_universe
from investment_research.platform.paths import INDIA_DATASETS_ROOT


# Peer snapshots older than this are treated as unusable context. Fundamentals
# move slowly, but a stale peer distorts the percentile the user's ticker lands
# on, which is the whole point of fetching peers.
DEFAULT_PEER_SNAPSHOT_MAX_AGE_DAYS = 45
DEFAULT_PEER_STATEMENT_MAX_AGE_DAYS = 550
DEFAULT_INDIA_MEMBERSHIP_PATH = (
    INDIA_DATASETS_ROOT / "bhavcopy_stores" / "pit_membership.parquet"
)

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


@dataclass(frozen=True)
class IndiaPeerCoverageReport:
    """Coverage and peer-quality gates for the supported India launch universe."""

    as_of_date: str
    supported_universe: str
    requested: int
    materialized: int
    classified_sectors: int
    eligible_fresh_snapshots: int
    sector_counts: dict[str, int]
    peer_quality_counts: dict[str, int]
    ticker_status: dict[str, dict[str, Any]]
    gates: dict[str, dict[str, Any]]

    @property
    def passed(self) -> bool:
        return bool(self.gates) and all(bool(item.get("passed")) for item in self.gates.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of_date": self.as_of_date,
            "supported_universe": self.supported_universe,
            "requested": self.requested,
            "materialized": self.materialized,
            "classified_sectors": self.classified_sectors,
            "eligible_fresh_snapshots": self.eligible_fresh_snapshots,
            "sector_counts": dict(sorted(self.sector_counts.items())),
            "peer_quality_counts": dict(sorted(self.peer_quality_counts.items())),
            "ticker_status": dict(sorted(self.ticker_status.items())),
            "gates": self.gates,
            "passed": self.passed,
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


def _india_membership_context(
    membership_path: str | Path = DEFAULT_INDIA_MEMBERSHIP_PATH,
    *,
    as_of_date: str,
) -> dict[str, str]:
    """Read PIT Nifty 500 tickers and canonical sectors at the boundary."""

    import pandas as pd
    from investment_research.data.fundamental.india_sectors import (
        UNCLASSIFIED_SECTOR,
        resolve_india_sector,
    )

    path = Path(membership_path)
    if not path.exists():
        raise FileNotFoundError(f"India membership store is missing: {path}")
    frame = pd.read_parquet(path)
    if frame.empty:
        return {}
    normalized = {str(column).strip().lower(): column for column in frame.columns}
    index_column = normalized.get("index_name") or normalized.get("index")
    if index_column:
        frame = frame[
            frame[index_column].astype(str).str.upper().str.replace(r"\s+", " ", regex=True).eq("NIFTY 500")
        ]
    boundary = pd.Timestamp(str(as_of_date)[:10])
    for key in ("membership_available_at", "available_at"):
        column = normalized.get(key)
        if column:
            values = pd.to_datetime(frame[column], errors="coerce").dt.tz_localize(None)
            frame = frame[values.isna() | values.le(boundary)]
            break
    effective_from = normalized.get("effective_from") or normalized.get("membership_effective_from")
    effective_to = normalized.get("effective_to") or normalized.get("membership_effective_to")
    if effective_from:
        values = pd.to_datetime(frame[effective_from], errors="coerce").dt.tz_localize(None)
        frame = frame[values.isna() | values.le(boundary)]
    if effective_to:
        values = pd.to_datetime(frame[effective_to], errors="coerce").dt.tz_localize(None)
        frame = frame[values.isna() | values.ge(boundary)]
    ticker_column = normalized.get("ticker") or normalized.get("symbol")
    if not ticker_column:
        raise ValueError(f"India membership store has no ticker/symbol column: {path}")
    sector_column = normalized.get("sector") or normalized.get("source_sector")
    industry_column = normalized.get("industry")
    context: dict[str, str] = {}
    for _, row in frame.iterrows():
        ticker = str(row.get(ticker_column) or "").strip().upper()
        if ticker and not ticker.endswith(".NS"):
            ticker += ".NS"
        if ticker:
            sector = resolve_india_sector(
                pit_sectors=(row.get(sector_column),) if sector_column else (),
                industries=(row.get(industry_column),) if industry_column else (),
            ).sector
            context[ticker] = sector or UNCLASSIFIED_SECTOR
    return dict(sorted(context.items()))


def _india_membership_tickers(
    membership_path: str | Path = DEFAULT_INDIA_MEMBERSHIP_PATH,
    *,
    as_of_date: str,
) -> list[str]:
    """Read the PIT Nifty 500 membership known at the requested boundary."""

    return list(_india_membership_context(membership_path, as_of_date=as_of_date))


def _coverage_report(
    tickers: Sequence[str],
    snapshots: Sequence[FundamentalSnapshot],
    *,
    as_of_date: str,
    sector_by_ticker: dict[str, str] | None = None,
) -> IndiaPeerCoverageReport:
    from investment_research.agents.fundamental.score_engine import (
        MIN_MARKET_REFERENCE_COUNT,
        ROBUST_SECTOR_PEER_COUNT,
    )
    from investment_research.data.fundamental.india_sectors import UNCLASSIFIED_SECTOR
    from investment_research.config.fundamental import MIN_SECTOR_PEER_COUNT

    normalized = sorted({str(ticker).strip().upper() for ticker in tickers if str(ticker).strip()})
    by_ticker = {
        str(snapshot.ticker).strip().upper(): snapshot
        for snapshot in snapshots
    }
    known_sectors = {
        str(ticker).strip().upper(): str(sector or UNCLASSIFIED_SECTOR)
        for ticker, sector in (sector_by_ticker or {}).items()
    }
    sector_counts: dict[str, int] = {}
    eligible_fresh: set[str] = set()
    classified = 0
    for ticker in normalized:
        snapshot = by_ticker.get(ticker)
        sector = known_sectors.get(ticker) or (
            str(snapshot.sector or "").strip() if snapshot is not None else UNCLASSIFIED_SECTOR
        )
        if sector and sector.upper() not in {"UNKNOWN", "UNCLASSIFIED"} and sector != UNCLASSIFIED_SECTOR:
            classified += 1
        if snapshot is None:
            continue
        age = (snapshot.source_freshness or {}).get("effective_statement_age_days")
        if age is None:
            age = (snapshot.source_freshness or {}).get("annual_statement_age_days")
        try:
            fresh = age is not None and int(age) <= DEFAULT_PEER_STATEMENT_MAX_AGE_DAYS
        except (TypeError, ValueError):
            fresh = False
        if snapshot.eligibility_status == "ELIGIBLE" and fresh:
            eligible_fresh.add(ticker)
            sector_counts[sector] = sector_counts.get(sector, 0) + 1

    market_count = len(eligible_fresh)
    ticker_status: dict[str, dict[str, Any]] = {}
    quality_counts: dict[str, int] = {}
    for ticker in normalized:
        snapshot = by_ticker.get(ticker)
        sector = known_sectors.get(ticker) or (
            str(snapshot.sector or UNCLASSIFIED_SECTOR) if snapshot else UNCLASSIFIED_SECTOR
        )
        reason = ""
        if ticker not in eligible_fresh:
            quality = "insufficient"
            reason = "missing, ineligible, or stale fundamental snapshot"
        elif market_count < MIN_MARKET_REFERENCE_COUNT:
            quality = "insufficient"
            reason = f"only {market_count} eligible fresh market references"
        elif sector_counts.get(sector, 0) >= ROBUST_SECTOR_PEER_COUNT:
            quality = "sector_robust"
        elif sector_counts.get(sector, 0) >= MIN_SECTOR_PEER_COUNT:
            quality = "sector_thin"
            reason = "valuation rank withheld"
        else:
            quality = "market_fallback"
            reason = "broad-market comparison; valuation rank withheld"
        quality_counts[quality] = quality_counts.get(quality, 0) + 1
        ticker_status[ticker] = {
            "sector": sector,
            "peer_quality": quality,
            "sector_eligible_count": sector_counts.get(sector, 0),
            "market_eligible_count": market_count,
            "reason": reason,
        }

    requested = len(normalized)
    sector_coverage = classified / requested if requested else 0.0
    snapshot_coverage = market_count / requested if requested else 0.0
    gates = {
        "classified_sector_coverage": {
            "passed": sector_coverage >= 0.95,
            "value": round(sector_coverage, 6),
            "minimum": 0.95,
        },
        "eligible_fresh_snapshot_coverage": {
            "passed": snapshot_coverage >= 0.90,
            "value": round(snapshot_coverage, 6),
            "minimum": 0.90,
            "max_statement_age_days": DEFAULT_PEER_STATEMENT_MAX_AGE_DAYS,
        },
        "explicit_peer_quality": {
            "passed": len(ticker_status) == requested,
            "value": len(ticker_status),
            "required": requested,
        },
    }
    return IndiaPeerCoverageReport(
        as_of_date=str(as_of_date)[:10],
        supported_universe="NIFTY 500",
        requested=requested,
        materialized=len(by_ticker),
        classified_sectors=classified,
        eligible_fresh_snapshots=market_count,
        sector_counts=sector_counts,
        peer_quality_counts=quality_counts,
        ticker_status=ticker_status,
        gates=gates,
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
        from investment_research.data.adapters.india_fundamental import IndiaFundamentalAdapter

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
    parser.add_argument("--as-of-date", default=date.today().isoformat(), help="Decision boundary (YYYY-MM-DD).")
    parser.add_argument(
        "--membership-path",
        default=str(DEFAULT_INDIA_MEMBERSHIP_PATH),
        help="PIT Nifty 500 membership parquet used by the India materializer.",
    )
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    db_path = args.db_path
    if not db_path:
        from investment_research.platform.settings.runtime import DEFAULT_DB_PATH

        db_path = DEFAULT_DB_PATH
    if normalize_contract_market(args.market) == "INDIA":
        tickers = _india_membership_tickers(
            args.membership_path,
            as_of_date=args.as_of_date,
        )
        if args.limit is not None:
            tickers = tickers[: args.limit]
        result = materialize_india_peer_snapshots(
            db_path=db_path,
            as_of_date=args.as_of_date,
            tickers=tickers,
            membership_path=args.membership_path,
        )
    else:
        result = refresh_peer_snapshots(market=args.market, db_path=db_path, limit=args.limit)
    print(json.dumps(result.to_dict(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
