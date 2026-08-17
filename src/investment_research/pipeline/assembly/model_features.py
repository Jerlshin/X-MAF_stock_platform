"""Resolve the LambdaMART feature frame for a run, and gate it on safety.

Two jobs that must stay together because the second one is what makes the first
safe to use:

**Resolution** picks where features come from, in fixed precedence. An explicit
panel path always wins, so a backtest or a reproduction stays pinned to a file.
Otherwise features are built live from current snapshots and cached sector
peers (US) or current adjusted prices and deterministic sector peers (India). A
prepared panel is only a fail-closed fallback — it is stale by construction, so
it is used last and still has to pass every gate.

**The safety gate** is not advisory. `assess_runtime_model_frame` can withhold
the frame entirely (quarantined artifact, stale panel, missing point-in-time
lineage) or drop individual rows that lack ownership evidence; a withheld frame
means the run scores deterministically instead, which is the correct answer
rather than a degraded one. Training a model does not promote it, and this is
where that rule is enforced at runtime.

Thin live coverage falls through to the prepared panel rather than scoring on
mostly-missing features, and every decision is recorded as a diagnostic so the
manifest can explain why a model was or was not used.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from investment_research.analysis.fundamental.feature_contract import get_market_contract_config
from investment_research.analysis.fundamental.live_feature_builder import build_live_model_frame
from investment_research.analysis.fundamental.live_india_feature_builder import (
    build_live_india_model_frame,
)
from investment_research.analysis.fundamental.peer_universe import (
    load_cached_market_snapshots,
    load_cached_peer_snapshots,
    merge_snapshot_universe,
)
from investment_research.contracts.fundamentals import FundamentalSnapshot
from investment_research.contracts.market import normalize_market
from investment_research.data.acquisition.us.regime_features import (
    build_regime_feature_frame,
)
from investment_research.analysis.model_integrity import (
    ModelSafetyPolicy,
    RuntimeModelSafety,
    assess_runtime_model_frame,
    load_model_safety_policy,
)
from investment_research.data.ownership.store import OwnershipStore
from investment_research.pipeline.assembly.diagnostics import compact_error
from investment_research.platform.settings.runtime import DEFAULT_MODEL_FEATURE_PANELS
from investment_research.platform.time import known_by_datetime


def default_model_feature_panel_for_market(market: str | None = "US") -> Path | None:
    """Return the default runtime model panel for markets that need one."""
    path = DEFAULT_MODEL_FEATURE_PANELS.get(normalize_market(market))
    if not path:
        return None
    resolved = Path(path)
    return resolved if resolved.exists() else None


def load_model_feature_frame(
    path: str | Path | None,
    tickers: list[str],
    *,
    as_of_date: str | date | pd.Timestamp | None = None,
) -> pd.DataFrame | None:
    """Load the latest rows on or before a decision date from a feature panel."""

    if not path:
        return None

    feature_path = Path(path)
    if not feature_path.exists():
        raise FileNotFoundError(f"Model feature panel not found: {feature_path}")

    frame = pd.read_parquet(feature_path)
    if "ticker" not in frame.columns:
        raise ValueError(f"Model feature panel is missing ticker column: {feature_path}")

    if "rebalance_date" in frame.columns:
        frame = frame.copy()
        frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"])
        if as_of_date is not None:
            decision_date = pd.Timestamp(as_of_date).normalize()
            frame = frame[frame["rebalance_date"].dt.normalize().le(decision_date)]
            if frame.empty:
                raise ValueError(
                    f"Model feature panel has no rows on or before {decision_date.date().isoformat()}."
                )
        frame = frame[frame["rebalance_date"].eq(frame["rebalance_date"].max())]

    ticker_set = set(tickers)
    frame = frame[frame["ticker"].astype(str).str.upper().isin(ticker_set)].copy()
    if frame.empty:
        raise ValueError("Model feature panel has no rows for the requested tickers.")
    return frame


@dataclass
class ModelFeatureResolution:
    """How this run obtained (or declined to obtain) a LambdaMART feature frame."""

    frame: pd.DataFrame | None = None
    source: str = "none"
    panel_path: Path | None = None
    status: str = "not_used"
    diagnostics: list[str] = field(default_factory=list)
    safety: RuntimeModelSafety | None = None
    price_frames: dict[str, pd.DataFrame] = field(default_factory=dict)


def _apply_model_safety(
    resolution: ModelFeatureResolution,
    frame: pd.DataFrame | None,
    *,
    market: str,
    as_of_date: str,
    policy: ModelSafetyPolicy,
) -> bool:
    """Attach a safety decision and clear the frame when any blocker fires."""

    safety = assess_runtime_model_frame(
        frame,
        market=market,
        decision_date=as_of_date,
        policy=policy,
    )
    resolution.safety = safety
    if safety.allowed:
        scorable = frame
        if safety.unscorable_rows and frame is not None:
            # Per-row disqualifications (currently: no point-in-time ownership
            # evidence) remove just those rows. The rest of the batch is still
            # scorable, so one ticker no longer disables the model for all.
            scorable = frame.drop(index=list(safety.unscorable_rows), errors="ignore")
            resolution.diagnostics.append(
                "data:model_feature_rows_dropped="
                f"{len(safety.unscorable_rows)}:missing_ownership_evidence"
            )
        resolution.frame = scorable
        resolution.diagnostics.append(
            "data:model_feature_safety=allowed:"
            f"artifact={safety.artifact_status},latest={safety.latest_rebalance_date},"
            f"age_days={safety.panel_age_days}"
        )
        return True

    codes = ",".join(safety.finding_codes) or "unclassified"
    resolution.frame = None
    resolution.source = "none"
    resolution.status = f"quarantined:{codes}"
    resolution.diagnostics.append(
        "data:model_feature_safety=quarantined:"
        f"artifact={safety.artifact_status},findings={codes}"
    )
    return False


def _build_live_regime_frame(as_of_date: pd.Timestamp) -> tuple[pd.DataFrame | None, str | None]:
    """Build the eight training-era regime columns for one as-of date."""
    start = (as_of_date - pd.Timedelta(days=500)).date().isoformat()
    end = (as_of_date + pd.Timedelta(days=10)).date().isoformat()
    try:
        frame = build_regime_feature_frame([as_of_date], start=start, end=end)
    except Exception as exc:
        return None, compact_error(exc)
    if frame is None or frame.empty:
        return None, "regime feature frame came back empty"
    return frame, None


def resolve_model_feature_frame(
    *,
    snapshots: list[FundamentalSnapshot],
    tickers: list[str],
    market: str,
    as_of_date: str,
    db_path: str | Path,
    explicit_panel: str | Path | None = None,
    use_live_features: bool = True,
    include_regime_features: bool = True,
    ownership_db_path: str | Path | None = None,
) -> ModelFeatureResolution:
    """Resolve the model feature frame, preferring live features where valid.

    Precedence:
      1. An explicit panel path always wins, so backtests and reproductions stay
         pinned to a fixed file.
      2. US builds its fundamental contract from current snapshots and cached
         sector peers; India builds its technical contract from current adjusted
         prices and deterministic sector peers.
      3. A prepared panel is only a fail-closed fallback and still has to pass
         the configured freshness and point-in-time lineage gates.
    """
    resolution = ModelFeatureResolution()
    policy = load_model_safety_policy(market)

    # Artifact approval is evaluated before any network-backed live feature
    # work. This makes a known-invalid saved model fail closed and cheaply.
    if not policy.artifact_permitted:
        _apply_model_safety(
            resolution,
            None,
            market=market,
            as_of_date=as_of_date,
            policy=policy,
        )
        return resolution

    if explicit_panel:
        panel_path = Path(explicit_panel)
        frame = load_model_feature_frame(panel_path, tickers, as_of_date=as_of_date)
        resolution.source = "panel"
        resolution.panel_path = panel_path
        resolution.status = "loaded"
        resolution.diagnostics.append(f"data:model_feature_panel={panel_path} (explicit override)")
        _apply_model_safety(
            resolution,
            frame,
            market=market,
            as_of_date=as_of_date,
            policy=policy,
        )
        return resolution

    config = get_market_contract_config(market)
    ownership_store = None
    if ownership_db_path is not None and Path(ownership_db_path).expanduser().exists():
        ownership_store = OwnershipStore(ownership_db_path)
    if use_live_features and config.market == "INDIA":
        try:
            from investment_research.data.projection.india.india_price_history import (
                IndiaPriceHistoryAdapter,
            )

            # Phase 4 makes India snapshot-derivable for fundamentals even
            # though its currently promoted contract is price-only. Use the
            # market-wide cache reader, which does not reject India based on
            # the old artifact's contract classification.
            peers = load_cached_market_snapshots(
                market=market,
                db_path=db_path,
                exclude_tickers=tickers,
                as_of_date=as_of_date,
            )
            universe = merge_snapshot_universe(snapshots, peers)
            price_adapter = IndiaPriceHistoryAdapter()
            known_by = known_by_datetime(as_of_date)
            live = build_live_india_model_frame(
                universe,
                requested_tickers=tickers,
                as_of_date=as_of_date,
                ownership_store=ownership_store,
                price_history_loader=lambda ticker, start, end: price_adapter.history(
                    ticker,
                    start,
                    end,
                    known_by=known_by,
                ),
            )
            requested_set = set(tickers)
            resolution.price_frames = {
                ticker: frame
                for ticker, frame in live.price_frames.items()
                if ticker in requested_set
            }
            resolution.diagnostics.extend(f"data:{item}" for item in live.diagnostics)
            if live.is_scorable():
                resolution.source = "live"
                resolution.status = (
                    f"live:peers={live.peer_count},coverage={live.coverage.min_row_coverage:.2f}"
                )
                if _apply_model_safety(
                    resolution,
                    live.frame,
                    market=market,
                    as_of_date=as_of_date,
                    policy=policy,
                ):
                    return resolution
            resolution.status = (
                f"live_rejected:coverage={live.coverage.min_row_coverage:.2f}"
                f",peers={live.peer_count}"
            )
        except Exception as exc:
            resolution.status = f"live_error:{compact_error(exc)}"
            resolution.diagnostics.append(
                f"data:live_india_model_features=error:{compact_error(exc)}"
            )

    if use_live_features and config.snapshot_derivable:
        try:
            peers = load_cached_peer_snapshots(
                market=market,
                db_path=db_path,
                exclude_tickers=tickers,
                as_of_date=as_of_date,
            )
            universe = merge_snapshot_universe(snapshots, peers)
            regime_frame = None
            if include_regime_features:
                regime_frame, regime_error = _build_live_regime_frame(pd.Timestamp(as_of_date).normalize())
                if regime_error:
                    resolution.diagnostics.append(f"data:live_regime_features=skipped:{regime_error}")

            live = build_live_model_frame(
                universe,
                requested_tickers=tickers,
                market=market,
                as_of_date=as_of_date,
                regime_frame=regime_frame,
                ownership_store=ownership_store,
            )
            requested_set = set(tickers)
            resolution.price_frames = {
                ticker: frame
                for ticker, frame in live.price_frames.items()
                if ticker in requested_set
            }
            resolution.diagnostics.extend(f"data:{item}" for item in live.diagnostics)

            if live.is_scorable():
                resolution.source = "live"
                resolution.status = (
                    f"live:peers={live.peer_count},coverage={live.coverage.min_row_coverage:.2f}"
                )
                if _apply_model_safety(
                    resolution,
                    live.frame,
                    market=market,
                    as_of_date=as_of_date,
                    policy=policy,
                ):
                    return resolution

            # Coverage too thin to trust. Fall through to the prepared panel
            # rather than scoring the model on mostly-missing features.
            resolution.status = (
                f"live_rejected:coverage={live.coverage.min_row_coverage:.2f}"
                f",peers={live.peer_count}"
            )
        except Exception as exc:
            resolution.status = f"live_error:{compact_error(exc)}"
            resolution.diagnostics.append(f"data:live_model_features=error:{compact_error(exc)}")

    fallback_panel = default_model_feature_panel_for_market(market)
    if fallback_panel is None:
        resolution.diagnostics.append(f"data:model_feature_panel=unavailable ({resolution.status})")
        return resolution

    try:
        frame = load_model_feature_frame(fallback_panel, tickers, as_of_date=as_of_date)
        resolution.source = "panel"
        resolution.panel_path = fallback_panel
        resolution.status = "panel_fallback" if resolution.status.startswith("live") else "loaded"
        resolution.diagnostics.append(
            f"data:model_feature_panel={fallback_panel} (prepared panel; not refreshed by this run)"
        )
        _apply_model_safety(
            resolution,
            frame,
            market=market,
            as_of_date=as_of_date,
            policy=policy,
        )
    except Exception as exc:
        resolution.status = f"skipped:{compact_error(exc)}"
        resolution.diagnostics.append(f"data:model_feature_panel=skipped:{compact_error(exc)}")

    return resolution

