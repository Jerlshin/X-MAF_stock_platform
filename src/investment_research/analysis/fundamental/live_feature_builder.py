"""Build live LambdaMART feature frames from fundamental snapshots."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from investment_research.analysis.fundamental.feature_contract import (
    MIN_LIVE_FEATURE_COVERAGE,
    FeatureCoverage,
    LambdamartFeatureContract,
    LambdamartFeatureContractError,
    get_market_contract_config,
    load_lambdamart_feature_contract,
)
from investment_research.analysis.fundamental.alpha_factors import build_alpha_factors
from investment_research.analysis.fundamental.sector_relative import (
    add_sector_relative_features,
)
from investment_research.data.acquisition.us.regime_features import (
    build_regime_feature_frame,
)
from investment_research.data.reference.benchmarks import US_SECTOR_ETFS
from investment_research.contracts.fundamentals import FundamentalSnapshot
from investment_research.contracts.factor_definitions import derive_statement_factors
from investment_research.analysis.fundamental.price_features import (
    compute_price_feature_snapshot,
    normalize_external_price_history,
)
from investment_research.data.acquisition.us.market_data import MarketDataService
from investment_research.analysis.ownership.model_features import enrich_panel_with_ownership
from investment_research.contracts.ownership import OwnershipEvidenceReader


DEFAULT_LIVE_REGIME_COLUMNS = (
    "regime_spy_3m_return",
    "regime_spy_12m_return",
    "regime_spy_price_to_200dma",
    "regime_vix_level",
    "regime_vix_3m_change",
    "regime_yield_curve_10y2y",
    "regime_fed_funds_rate",
    "regime_fed_funds_12m_change",
)
DEFAULT_PRICE_LOOKBACK_DAYS = 550
MAX_LIVE_PRICE_AGE_DAYS = 10
PriceHistoryLoader = Callable[[str, str, str], pd.DataFrame]


def _as_timestamp(value: Any | None) -> pd.Timestamp | None:
    if value in (None, ""):
        return None
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return None
    return pd.Timestamp(parsed).normalize()


def _resolve_as_of_date(
    snapshots: Sequence[FundamentalSnapshot],
    as_of_date: str | date | pd.Timestamp | None,
) -> pd.Timestamp:
    explicit = _as_timestamp(as_of_date)
    if explicit is not None:
        return explicit

    snapshot_dates = [
        parsed
        for parsed in (_as_timestamp(snapshot.as_of_date) for snapshot in snapshots)
        if parsed is not None
    ]
    if snapshot_dates:
        return max(snapshot_dates)
    return pd.Timestamp(date.today()).normalize()


def _numeric(value: Any) -> float:
    if value is None:
        return np.nan
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return np.nan
    return parsed if pd.notna(parsed) else np.nan


def _safe_divide(numerator: Any, denominator: Any) -> float:
    numerator = _numeric(numerator)
    denominator = _numeric(denominator)
    if pd.isna(numerator) or pd.isna(denominator) or denominator == 0:
        return np.nan
    return float(numerator / denominator)


def _series_values(period_map: Mapping[str, Any]) -> list[float]:
    values = [_numeric(value) for value in period_map.values()]
    return [value for value in values if pd.notna(value)]


def _cagr(values: Sequence[float]) -> float:
    if len(values) < 2:
        return np.nan
    start = _numeric(values[-1])
    end = _numeric(values[0])
    periods = len(values) - 1
    if pd.isna(start) or pd.isna(end) or start <= 0 or end <= 0 or periods <= 0:
        return np.nan
    return float((end / start) ** (1.0 / periods) - 1.0)


def _growth(current: Any, previous: Any) -> float:
    current = _numeric(current)
    previous = _numeric(previous)
    if pd.isna(current) or pd.isna(previous) or previous == 0:
        return np.nan
    return float((current - previous) / abs(previous))


def _acceleration(values: Sequence[float]) -> float:
    if len(values) < 3:
        return np.nan
    recent = _growth(values[0], values[1])
    prior = _growth(values[1], values[2])
    if pd.isna(recent) or pd.isna(prior):
        return np.nan
    return float(recent - prior)


def _latest_statement_value(
    snapshot: FundamentalSnapshot,
    statement_names: Sequence[str],
    field_candidates: Sequence[str],
) -> float:
    for statement_name in statement_names:
        statement = snapshot.raw_statements.get(statement_name, {})
        if not isinstance(statement, Mapping):
            continue
        for _period, fields in statement.items():
            if not isinstance(fields, Mapping):
                continue
            for candidate in field_candidates:
                value = _numeric(fields.get(candidate))
                if pd.notna(value):
                    return value
    return np.nan


def _snapshot_base_metrics(snapshot: FundamentalSnapshot) -> dict[str, Any]:
    derived = snapshot.derived_metrics
    revenue_series = _series_values(derived.get("annual_revenue", {}))
    net_income_series = _series_values(derived.get("annual_net_income", {}))
    fcf_series = _series_values(derived.get("annual_free_cash_flow", {}))

    revenue = _numeric(derived.get("latest_revenue"))
    operating_income = _numeric(derived.get("latest_operating_income"))
    net_income = _numeric(derived.get("latest_net_income"))
    ebitda = _numeric(derived.get("latest_ebitda"))
    free_cash_flow = _numeric(derived.get("latest_free_cash_flow"))
    operating_cash_flow = _numeric(derived.get("latest_operating_cash_flow"))
    total_debt = _numeric(derived.get("latest_total_debt"))
    cash = _numeric(derived.get("latest_cash"))
    equity = _numeric(derived.get("latest_equity"))
    current_assets = _numeric(derived.get("latest_current_assets"))
    current_liabilities = _numeric(derived.get("latest_current_liabilities"))
    market_cap = _numeric(derived.get("market_cap"))

    total_assets = _numeric(derived.get("latest_total_assets"))
    if pd.isna(total_assets):
        total_assets = _latest_statement_value(
            snapshot,
            ("annual_balance_sheet", "quarterly_balance_sheet"),
            ("Total Assets", "TotalAssets", "Assets"),
        )

    gross_profit = _numeric(derived.get("latest_gross_profit"))
    if pd.isna(gross_profit):
        gross_profit = _latest_statement_value(
            snapshot,
            ("annual_income_statement", "quarterly_income_statement"),
            ("Gross Profit", "GrossProfit"),
        )

    interest_expense = _numeric(derived.get("latest_interest_expense"))
    if pd.isna(interest_expense):
        interest_expense = _latest_statement_value(
            snapshot,
            ("annual_income_statement", "quarterly_income_statement"),
            ("Interest Expense", "InterestExpense", "InterestAndDebtExpense"),
        )

    pe_ratio = _safe_divide(market_cap, net_income)
    if pd.isna(pe_ratio):
        pe_ratio = _numeric(derived.get("pe_ratio_fallback"))
    pb_ratio = _safe_divide(market_cap, equity)
    if pd.isna(pb_ratio):
        pb_ratio = _numeric(derived.get("pb_ratio_fallback"))

    invested_capital = equity + total_debt - cash
    enterprise_value = market_cap + total_debt - cash
    eps_growth = _growth(net_income_series[0], net_income_series[1]) if len(net_income_series) >= 2 else np.nan

    factor_inputs = dict(derived)
    factor_inputs["market_cap"] = market_cap
    statement_factors = derive_statement_factors(factor_inputs, sector=snapshot.sector)

    return {
        "sector": snapshot.sector or "Unknown",
        "market_cap": market_cap,
        "roe": _safe_divide(net_income, equity),
        "roa": _safe_divide(net_income, total_assets),
        "roic": _safe_divide(operating_income * (1.0 - 0.21), invested_capital),
        "operating_margin": _safe_divide(operating_income, revenue),
        "gross_margin": _safe_divide(gross_profit, revenue),
        "fcf_conversion": _safe_divide(free_cash_flow, net_income),
        "ocf_ebitda": _safe_divide(operating_cash_flow, ebitda),
        "revenue_cagr": _cagr(revenue_series),
        "revenue_acceleration": _acceleration(revenue_series),
        "eps_growth": eps_growth,
        "fcf_growth": _cagr(fcf_series),
        "debt_to_equity": _safe_divide(total_debt, equity),
        "current_ratio": _safe_divide(current_assets, current_liabilities),
        "net_debt_ebitda": _safe_divide(total_debt - cash, ebitda),
        "interest_coverage": _safe_divide(operating_income, abs(interest_expense)),
        "pe_ratio": pe_ratio,
        "pb_ratio": pb_ratio,
        "ev_ebitda": _safe_divide(enterprise_value, ebitda),
        "price_to_fcf": _safe_divide(market_cap, free_cash_flow),
        "peg_ratio": _safe_divide(pe_ratio, eps_growth * 100.0) if pd.notna(eps_growth) and eps_growth > 0 else np.nan,
        "revenue_ttm": revenue,
        "net_income_ttm": net_income,
        "fcf_ttm": free_cash_flow,
        **statement_factors,
    }


def build_snapshot_factor_row(snapshot: FundamentalSnapshot, rebalance_date: pd.Timestamp) -> dict[str, Any]:
    base_metrics = _snapshot_base_metrics(snapshot)
    factors = build_alpha_factors(base_metrics)
    sector = str(base_metrics.get("sector") or snapshot.sector or "Unknown")
    market = snapshot.market or "US"
    query_id = rebalance_date.strftime("%Y%m%d")
    return {
        "rebalance_date": rebalance_date,
        "ticker": snapshot.ticker,
        "market": market,
        "sector": sector,
        "benchmark_etf": US_SECTOR_ETFS.get(sector, US_SECTOR_ETFS["Unknown"]) if market == "US" else None,
        "query_id": query_id,
        "query_id_mkt": f"{query_id}_{market}",
        "query_id_sector": f"{query_id}_{market}_{sector}",
        "fundamental_available_at": _as_timestamp(snapshot.as_of_date),
        "fundamental_period_end": _as_timestamp(snapshot.fiscal_period_end),
        "market_cap": base_metrics["market_cap"],
        **factors,
    }


def _attach_price_features(
    frame: pd.DataFrame,
    histories: Mapping[str, pd.DataFrame],
    *,
    as_of_date: pd.Timestamp,
    maximum_price_age_days: int,
) -> tuple[pd.DataFrame, tuple[str, ...]]:
    enriched = frame.copy()
    normalized_histories = {
        str(ticker).strip().upper(): history for ticker, history in histories.items()
    }
    failures: list[str] = []
    payloads: list[dict[str, Any]] = []
    for row in enriched.itertuples(index=False):
        ticker = str(row.ticker).strip().upper()
        history = normalized_histories.get(ticker)
        try:
            snapshot = compute_price_feature_snapshot(
                normalize_external_price_history(history),
                as_of_date,
            )
        except Exception as exc:
            failures.append(f"{ticker}:{type(exc).__name__}")
            payloads.append({})
            continue
        if not snapshot.features or snapshot.as_of_date is None:
            failures.append(f"{ticker}:empty")
            payloads.append({})
            continue
        age = int((as_of_date - snapshot.as_of_date).days)
        if age > maximum_price_age_days:
            failures.append(f"{ticker}:stale_{age}d")
            payloads.append({})
            continue
        payloads.append(
            {
                **snapshot.features,
                "price_feature_as_of_date": snapshot.as_of_date,
                "price_as_of_date": snapshot.as_of_date,
                "price_adjustment_status": snapshot.adjustment_status,
            }
        )
    price_frame = pd.DataFrame(payloads, index=enriched.index)
    for column in price_frame.columns:
        enriched[column] = price_frame[column]
    return enriched, tuple(failures)


def _contract_needs_price_history(contract: LambdamartFeatureContract) -> bool:
    return any(
        column.startswith(("price_momentum_", "price_volatility_", "price_drawdown_"))
        or column in {"price_close", "price_to_50dma", "price_to_200dma", "avg_volume_3m", "volume_trend_1m_12m"}
        for column in contract.feature_columns
    )


def _attach_regime_features(
    frame: pd.DataFrame,
    *,
    as_of_date: pd.Timestamp,
    regime_frame: pd.DataFrame | None,
    fetch_regime_features: bool,
) -> pd.DataFrame:
    enriched = frame.copy()
    if regime_frame is not None:
        regime = regime_frame.copy()
    elif fetch_regime_features:
        start = (as_of_date - pd.Timedelta(days=500)).date().isoformat()
        end = (as_of_date + pd.Timedelta(days=10)).date().isoformat()
        regime = build_regime_feature_frame([as_of_date], start=start, end=end)
    else:
        regime = pd.DataFrame({"rebalance_date": [as_of_date]})

    if "rebalance_date" in regime.columns:
        regime["rebalance_date"] = pd.to_datetime(regime["rebalance_date"]).dt.normalize()
        enriched = enriched.merge(regime, on="rebalance_date", how="left")

    for column in DEFAULT_LIVE_REGIME_COLUMNS:
        if column not in enriched.columns:
            enriched[column] = np.nan
    return enriched


def _resolve_contract(
    feature_contract: LambdamartFeatureContract | None,
    market: str | None,
) -> LambdamartFeatureContract:
    """Resolve the contract for a market, refusing markets this builder cannot serve."""
    if feature_contract is not None:
        return feature_contract
    config = get_market_contract_config(market)
    if not config.snapshot_derivable:
        raise LambdamartFeatureContractError(
            f"The {config.market} LambdaMART contract is price/technical and cannot be built "
            f"from FundamentalSnapshot objects. Its {config.expected_feature_count} features "
            "require a price panel (momentum, volatility, drawdown, delivery). Building it here "
            "would satisfy the contract only by filling every feature with NaN."
        )
    return load_lambdamart_feature_contract(config.market)


def build_live_lambdamart_feature_frame(
    snapshots: Iterable[FundamentalSnapshot],
    *,
    as_of_date: str | date | pd.Timestamp | None = None,
    feature_contract: LambdamartFeatureContract | None = None,
    regime_frame: pd.DataFrame | None = None,
    fetch_regime_features: bool = False,
    market: str | None = "US",
    price_history_by_ticker: Mapping[str, pd.DataFrame] | None = None,
    maximum_price_age_days: int = MAX_LIVE_PRICE_AGE_DAYS,
    ownership_store: OwnershipEvidenceReader | None = None,
) -> pd.DataFrame:
    """
    Convert live fundamental snapshots into a LambdaMART-compatible feature panel.

    The returned frame contains one row per ticker, the current `query_id`, and
    model feature columns ordered according to the saved artifact contract.

    Sector-relative features are computed across every snapshot passed in, so
    callers wanting valid percentiles and z-scores must supply a peer universe
    here and narrow to their tickers of interest afterwards.
    """
    snapshot_list = list(snapshots)
    if not snapshot_list:
        raise ValueError("At least one FundamentalSnapshot is required.")

    rebalance_date = _resolve_as_of_date(snapshot_list, as_of_date)
    rows = [build_snapshot_factor_row(snapshot, rebalance_date) for snapshot in snapshot_list]
    frame = pd.DataFrame(rows)
    frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"]).dt.normalize()

    if price_history_by_ticker is not None:
        frame, _ = _attach_price_features(
            frame,
            price_history_by_ticker,
            as_of_date=rebalance_date,
            maximum_price_age_days=maximum_price_age_days,
        )
    if ownership_store is not None:
        frame = enrich_panel_with_ownership(frame, ownership_store)

    frame = add_sector_relative_features(frame)
    frame = _attach_regime_features(
        frame,
        as_of_date=rebalance_date,
        regime_frame=regime_frame,
        fetch_regime_features=fetch_regime_features,
    )

    contract = _resolve_contract(feature_contract, market)
    return contract.align_frame(
        frame,
        fill_missing_features=True,
        include_extra_columns=price_history_by_ticker is not None or ownership_store is not None,
    )


@dataclass(frozen=True)
class LiveFeatureFrame:
    """A live-built feature panel with the evidence needed to trust or reject it."""

    frame: pd.DataFrame
    contract: LambdamartFeatureContract
    coverage: FeatureCoverage
    peer_count: int
    requested_count: int
    diagnostics: tuple[str, ...] = ()
    blocking_reasons: tuple[str, ...] = ()
    price_frames: Mapping[str, pd.DataFrame] = field(default_factory=dict)

    def is_scorable(self, minimum_row_coverage: float = MIN_LIVE_FEATURE_COVERAGE) -> bool:
        return (
            not self.blocking_reasons
            and not self.frame.empty
            and self.coverage.is_sufficient(minimum_row_coverage)
        )


def build_live_model_frame(
    snapshots: Iterable[FundamentalSnapshot],
    *,
    requested_tickers: Sequence[str],
    market: str | None = "US",
    as_of_date: str | date | pd.Timestamp | None = None,
    feature_contract: LambdamartFeatureContract | None = None,
    regime_frame: pd.DataFrame | None = None,
    fetch_regime_features: bool = False,
    market_data_service: MarketDataService | None = None,
    price_history_loader: PriceHistoryLoader | None = None,
    price_history_by_ticker: Mapping[str, pd.DataFrame] | None = None,
    maximum_price_age_days: int = MAX_LIVE_PRICE_AGE_DAYS,
    ownership_store: OwnershipEvidenceReader | None = None,
) -> LiveFeatureFrame:
    """
    Build live features over a peer universe, then narrow to the requested tickers.

    ``snapshots`` should contain the requested tickers *and* their sector peers.
    Sector-relative percentiles and z-scores are computed over the full set —
    matching how they were computed during training — and only afterwards is the
    frame reduced to the tickers the caller actually asked about. Narrowing
    first would leave most sectors below ``MIN_SECTOR_RELATIVE_PEERS`` and blank
    out the majority of the contract.
    """
    snapshot_list = list(snapshots)
    requested = [str(ticker).strip().upper() for ticker in requested_tickers if str(ticker).strip()]
    requested_set = set(requested)
    contract = _resolve_contract(feature_contract, market)
    diagnostics: list[str] = []
    blocking_reasons: list[str] = []

    if _contract_needs_price_history(contract) and price_history_by_ticker is None:
        if price_history_loader is None:
            service = market_data_service or MarketDataService()
            price_history_loader = service.fetch_price_history
        decision = _resolve_as_of_date(snapshot_list, as_of_date)
        start = (decision - pd.Timedelta(days=DEFAULT_PRICE_LOOKBACK_DAYS)).date().isoformat()
        end = (decision + pd.Timedelta(days=1)).date().isoformat()
        loaded_histories: dict[str, pd.DataFrame] = {}
        failures: list[str] = []
        for snapshot in snapshot_list:
            ticker = str(snapshot.ticker).strip().upper()
            try:
                loaded_histories[ticker] = price_history_loader(ticker, start, end)
            except Exception as exc:
                failures.append(f"{ticker}:{type(exc).__name__}")
        price_history_by_ticker = loaded_histories
        if failures:
            diagnostics.append(f"live_features: price history unavailable for {failures}")

    needs_ownership = any(column.startswith("ownership_") for column in contract.feature_columns)
    if needs_ownership and ownership_store is None:
        reason = "phase-5 ownership contract has no point-in-time ownership store"
        blocking_reasons.append(reason)
        diagnostics.append(f"live_features: {reason}; model score withheld")

    full_frame = build_live_lambdamart_feature_frame(
        snapshot_list,
        as_of_date=as_of_date,
        feature_contract=feature_contract,
        regime_frame=regime_frame,
        fetch_regime_features=fetch_regime_features,
        market=market,
        price_history_by_ticker=price_history_by_ticker,
        maximum_price_age_days=maximum_price_age_days,
        ownership_store=ownership_store,
    )

    narrowed = full_frame[full_frame["ticker"].astype(str).str.upper().isin(requested_set)].copy()
    coverage = contract.measure_coverage(narrowed)
    peer_count = int(len(full_frame)) - int(len(narrowed))

    diagnostics.append(
        f"live_features: built over {len(full_frame)} rows "
        f"({len(narrowed)} requested + {peer_count} peers); {coverage.summary()}"
    )
    missing_requested = sorted(requested_set - set(narrowed["ticker"].astype(str).str.upper()))
    if missing_requested:
        diagnostics.append(f"live_features: no snapshot for {missing_requested}")
    if needs_ownership and ownership_store is not None and "ownership_evidence_available" in narrowed:
        missing_evidence = narrowed.loc[
            pd.to_numeric(narrowed["ownership_evidence_available"], errors="coerce")
            .fillna(0.0)
            .le(0.0),
            "ticker",
        ].astype(str).tolist()
        if missing_evidence:
            reason = f"point-in-time ownership evidence missing for {sorted(missing_evidence)}"
            blocking_reasons.append(reason)
            diagnostics.append(f"live_features: {reason}; model score withheld")
    if not coverage.is_sufficient():
        diagnostics.append(
            f"live_features: coverage {coverage.min_row_coverage:.2f} below "
            f"{MIN_LIVE_FEATURE_COVERAGE:.2f}; model score withheld"
        )

    return LiveFeatureFrame(
        frame=narrowed,
        contract=contract,
        coverage=coverage,
        peer_count=peer_count,
        requested_count=len(narrowed),
        diagnostics=tuple(diagnostics),
        blocking_reasons=tuple(blocking_reasons),
        price_frames=dict(price_history_by_ticker or {}),
    )
