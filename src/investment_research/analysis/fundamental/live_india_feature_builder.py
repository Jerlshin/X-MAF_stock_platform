"""Build fresh India LambdaMART features from adjusted daily price history."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Callable, Iterable, Sequence

import pandas as pd

from investment_research.analysis.fundamental.feature_contract import (
    MIN_LIVE_FEATURE_COVERAGE,
    LambdamartFeatureContract,
    load_lambdamart_feature_contract,
)
from investment_research.analysis.fundamental.live_feature_builder import (
    LiveFeatureFrame,
    build_snapshot_factor_row,
)
from investment_research.analysis.fundamental.sector_relative import (
    MIN_SECTOR_RELATIVE_PEERS,
    RAW_FACTOR_FEATURES,
    add_sector_relative_features,
)
from investment_research.data.reference.india_sectors import canonicalize_india_sector
from investment_research.analysis.fundamental.price_features import (
    compute_price_feature_snapshot,
    normalize_external_price_history,
)
from investment_research.data.acquisition.us.market_data import MarketDataService
from investment_research.contracts.fundamentals import FundamentalSnapshot
from investment_research.analysis.ownership.model_features import enrich_panel_with_ownership
from investment_research.contracts.ownership import OwnershipEvidenceReader
from investment_research.platform.paths import INDIA_DATASETS_ROOT


DEFAULT_INDIA_REFERENCE_PANEL = (
    INDIA_DATASETS_ROOT
    / "lambdamart"
    / "v3_bhavcopy"
    / "training_inputs"
    / "lambdamart_raw_IN_prepared.parquet"
)
DEFAULT_PEERS_PER_SECTOR = 10
DEFAULT_PRICE_LOOKBACK_DAYS = 550
MAX_LIVE_PRICE_AGE_DAYS = 10

PriceHistoryLoader = Callable[[str, str, str], pd.DataFrame]


def _normalized_ticker(value: object) -> str:
    ticker = str(value or "").strip().upper()
    if ticker and "." not in ticker:
        ticker = f"{ticker}.NS"
    return ticker


def _reference_universe(
    panel_path: str | Path,
    *,
    as_of_date: pd.Timestamp,
    reference_frame: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, pd.Timestamp | None]:
    """Load the newest sector membership snapshot known by the decision date."""

    if reference_frame is None:
        path = Path(panel_path)
        if not path.exists():
            return pd.DataFrame(columns=["ticker", "sector"]), None
        try:
            frame = pd.read_parquet(path, columns=["rebalance_date", "ticker", "sector"])
        except Exception:
            frame = pd.read_parquet(path)
    else:
        frame = reference_frame.copy()

    if frame.empty or "ticker" not in frame.columns:
        return pd.DataFrame(columns=["ticker", "sector"]), None
    frame = frame.copy()
    source_date: pd.Timestamp | None = None
    if "rebalance_date" in frame.columns:
        frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"], errors="coerce").dt.normalize()
        eligible = frame.loc[frame["rebalance_date"].le(as_of_date)]
        if eligible.empty:
            return pd.DataFrame(columns=["ticker", "sector"]), None
        source_date = pd.Timestamp(eligible["rebalance_date"].max()).normalize()
        frame = eligible.loc[eligible["rebalance_date"].eq(source_date)].copy()

    frame["ticker"] = frame["ticker"].map(_normalized_ticker)
    if "sector" not in frame.columns:
        frame["sector"] = "Unknown"
    frame["sector"] = frame["sector"].map(canonicalize_india_sector)
    frame = frame.loc[frame["ticker"].ne("")]
    return (
        frame[["ticker", "sector"]]
        .drop_duplicates(subset=["ticker"], keep="last")
        .sort_values("ticker")
        .reset_index(drop=True),
        source_date,
    )


def _select_live_universe(
    requested_tickers: Sequence[str],
    snapshots: Iterable[FundamentalSnapshot],
    reference: pd.DataFrame,
    *,
    peers_per_sector: int,
) -> tuple[list[str], dict[str, str], list[str]]:
    requested = list(dict.fromkeys(_normalized_ticker(ticker) for ticker in requested_tickers))
    requested = [ticker for ticker in requested if ticker]
    sector_by_ticker = {
        str(row.ticker): str(row.sector)
        for row in reference.itertuples(index=False)
    }
    for snapshot in snapshots:
        ticker = _normalized_ticker(snapshot.ticker)
        snapshot_sector = canonicalize_india_sector(snapshot.sector)
        if ticker and (ticker not in sector_by_ticker or sector_by_ticker[ticker] == "Unknown"):
            sector_by_ticker[ticker] = snapshot_sector

    diagnostics: list[str] = []
    selected = list(requested)
    selected_set = set(selected)
    for ticker in requested:
        sector = sector_by_ticker.get(ticker, "Unknown")
        if sector == "Unknown":
            diagnostics.append(f"india_live_features: sector unavailable for {ticker}; using Unknown peer bucket")
        peers = reference.loc[
            reference["sector"].eq(sector) & ~reference["ticker"].isin(selected_set),
            "ticker",
        ].head(max(peers_per_sector, MIN_SECTOR_RELATIVE_PEERS)).tolist()
        for peer in peers:
            if peer not in selected_set:
                selected.append(peer)
                selected_set.add(peer)

    return selected, sector_by_ticker, diagnostics


def _empty_live_frame(contract: LambdamartFeatureContract) -> pd.DataFrame:
    columns = [
        "query_id",
        "ticker",
        "rebalance_date",
        "market",
        "sector",
        "query_id_mkt",
        "query_id_sector",
        *contract.feature_columns,
        "price_as_of_date",
    ]
    return pd.DataFrame(columns=list(dict.fromkeys(columns)))


def build_live_india_model_frame(
    snapshots: Iterable[FundamentalSnapshot],
    *,
    requested_tickers: Sequence[str],
    as_of_date: str | date | pd.Timestamp,
    feature_contract: LambdamartFeatureContract | None = None,
    reference_panel_path: str | Path = DEFAULT_INDIA_REFERENCE_PANEL,
    reference_frame: pd.DataFrame | None = None,
    market_data_service: MarketDataService | None = None,
    price_history_loader: PriceHistoryLoader | None = None,
    peers_per_sector: int = DEFAULT_PEERS_PER_SECTOR,
    maximum_price_age_days: int = MAX_LIVE_PRICE_AGE_DAYS,
    ownership_store: OwnershipEvidenceReader | None = None,
) -> LiveFeatureFrame:
    """Build and validate fresh India model rows over deterministic sector peers.

    Sector membership comes from the latest prepared panel not after the
    decision date. Production callers inject the PIT-filtered India price
    repository loader. ``market_data_service`` is retained only as an explicit
    external fallback for callers that deliberately opt into it.
    """

    decision = pd.Timestamp(as_of_date).normalize()
    contract = feature_contract or load_lambdamart_feature_contract("INDIA")
    snapshot_list = list(snapshots)
    snapshot_by_ticker = {
        _normalized_ticker(snapshot.ticker): snapshot for snapshot in snapshot_list
    }
    requested = list(dict.fromkeys(_normalized_ticker(ticker) for ticker in requested_tickers))
    requested = [ticker for ticker in requested if ticker]
    reference, reference_date = _reference_universe(
        reference_panel_path,
        as_of_date=decision,
        reference_frame=reference_frame,
    )
    universe, sectors, diagnostics = _select_live_universe(
        requested,
        snapshot_list,
        reference,
        peers_per_sector=peers_per_sector,
    )

    default_price_source = "injected_price_history"
    if price_history_loader is None:
        if market_data_service is None:
            raise ValueError(
                "India live model features require a repository-backed "
                "price_history_loader"
            )
        price_history_loader = market_data_service.fetch_price_history
        default_price_source = "market_data_service_explicit_fallback"

    start = (decision - pd.Timedelta(days=DEFAULT_PRICE_LOOKBACK_DAYS)).date().isoformat()
    # yfinance's end is exclusive; one extra day includes the decision date.
    end = (decision + pd.Timedelta(days=1)).date().isoformat()
    query_id = decision.strftime("%Y%m%d")
    rows: list[dict[str, object]] = []
    price_frames: dict[str, pd.DataFrame] = {}
    failures: list[str] = []
    stale: list[str] = []
    for ticker in universe:
        try:
            history = price_history_loader(ticker, start, end)
            price_frames[ticker] = history.copy()
            price_source = str(history.attrs.get("price_source") or default_price_source)
            snapshot = compute_price_feature_snapshot(
                normalize_external_price_history(history),
                decision,
            )
        except Exception as exc:
            failures.append(f"{ticker}:{type(exc).__name__}")
            continue
        if not snapshot.features or snapshot.as_of_date is None:
            failures.append(f"{ticker}:empty")
            continue
        price_age_days = int((decision - snapshot.as_of_date).days)
        if price_age_days > maximum_price_age_days:
            stale.append(f"{ticker}:{price_age_days}d")
            continue

        sector = sectors.get(ticker, "Unknown")
        fundamental_payload: dict[str, object] = {}
        fundamental_snapshot = snapshot_by_ticker.get(ticker)
        if fundamental_snapshot is not None:
            snapshot_row = build_snapshot_factor_row(fundamental_snapshot, decision)
            fundamental_payload = {
                key: value
                for key, value in snapshot_row.items()
                if key not in {
                    "rebalance_date",
                    "ticker",
                    "market",
                    "sector",
                    "benchmark_etf",
                    "query_id",
                    "query_id_mkt",
                    "query_id_sector",
                }
            }
        rows.append(
            {
                **fundamental_payload,
                "rebalance_date": decision,
                "ticker": ticker,
                "market": "IN",
                "sector": sector,
                "query_id": query_id,
                "query_id_mkt": f"{query_id}_IN",
                "query_id_sector": f"{query_id}_IN_{sector}",
                "price_as_of_date": snapshot.as_of_date,
                "price_feature_as_of_date": snapshot.as_of_date,
                "price_adjustment_status": snapshot.adjustment_status,
                "sector_reference_date": reference_date,
                "price_source": price_source,
                **snapshot.features,
            }
        )

    if failures:
        diagnostics.append(f"india_live_features: price history unavailable for {failures}")
    if stale:
        diagnostics.append(
            "india_live_features: rejected stale price history "
            f"(maximum={maximum_price_age_days}d): {stale}"
        )
    if not rows:
        empty = _empty_live_frame(contract)
        coverage = contract.measure_coverage(empty)
        diagnostics.append("india_live_features: no usable live price rows; model score withheld")
        blocking = []
        if any(column in RAW_FACTOR_FEATURES for column in contract.feature_columns):
            blocking.append("phase-4 India contract has no usable price/fundamental rows")
        if any(column.startswith("ownership_") for column in contract.feature_columns):
            blocking.append("phase-5 ownership contract has no usable ownership rows")
        return LiveFeatureFrame(
            frame=empty,
            contract=contract,
            coverage=coverage,
            peer_count=0,
            requested_count=0,
            diagnostics=tuple(diagnostics),
            blocking_reasons=tuple(blocking),
            price_frames=price_frames,
        )

    full_frame = add_sector_relative_features(pd.DataFrame(rows))
    if ownership_store is not None:
        full_frame = enrich_panel_with_ownership(full_frame, ownership_store)
    aligned = contract.align_frame(
        full_frame,
        fill_missing_features=True,
        include_extra_columns=True,
    )
    requested_set = set(requested)
    narrowed = aligned.loc[aligned["ticker"].isin(requested_set)].copy()
    coverage = contract.measure_coverage(narrowed)
    missing_requested = sorted(requested_set - set(narrowed["ticker"].astype(str)))
    peer_count = int(len(aligned) - len(narrowed))
    blocking: list[str] = []
    diagnostics.append(
        f"india_live_features: built over {len(aligned)} rows "
        f"({len(narrowed)} requested + {peer_count} peers); {coverage.summary()}"
    )
    if reference_date is not None:
        diagnostics.append(
            f"india_live_features: sector_reference_date={reference_date.date().isoformat()}"
        )
    if missing_requested:
        diagnostics.append(f"india_live_features: no usable row for {missing_requested}")
    needs_fundamentals = any(column in RAW_FACTOR_FEATURES for column in contract.feature_columns)
    if needs_fundamentals:
        missing_fundamentals = sorted(
            ticker for ticker in requested_set if ticker not in snapshot_by_ticker
        )
        if missing_fundamentals:
            reason = f"phase-4 fundamental snapshots missing for {missing_fundamentals}"
            blocking.append(reason)
            diagnostics.append(f"india_live_features: {reason}; model score withheld")
    needs_ownership = any(column.startswith("ownership_") for column in contract.feature_columns)
    if needs_ownership and ownership_store is None:
        reason = "phase-5 ownership contract has no point-in-time ownership store"
        blocking.append(reason)
        diagnostics.append(f"india_live_features: {reason}; model score withheld")
    elif needs_ownership and "ownership_evidence_available" in narrowed:
        missing_ownership = narrowed.loc[
            pd.to_numeric(narrowed["ownership_evidence_available"], errors="coerce")
            .fillna(0.0)
            .le(0.0),
            "ticker",
        ].astype(str).tolist()
        if missing_ownership:
            reason = f"point-in-time ownership evidence missing for {sorted(missing_ownership)}"
            blocking.append(reason)
            diagnostics.append(f"india_live_features: {reason}; model score withheld")
    if not coverage.is_sufficient(MIN_LIVE_FEATURE_COVERAGE):
        diagnostics.append(
            f"india_live_features: coverage {coverage.min_row_coverage:.2f} below "
            f"{MIN_LIVE_FEATURE_COVERAGE:.2f}; model score withheld"
        )

    return LiveFeatureFrame(
        frame=narrowed,
        contract=contract,
        coverage=coverage,
        peer_count=peer_count,
        requested_count=len(narrowed),
        diagnostics=tuple(diagnostics),
        blocking_reasons=tuple(blocking),
        price_frames=price_frames,
    )
