"""Versioned experimental contracts for factor-plan Phases 4 through 6."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import pandas as pd

from investment_research.research.datasets.builder import (
    INDIA_PRICE_SECTOR_FEATURES,
    RAW_FACTOR_FEATURES,
)
from investment_research.analysis.ownership.model_features import (
    COMMON_OWNERSHIP_MODEL_FEATURES,
    INDIA_OWNERSHIP_MODEL_FEATURES,
    OWNERSHIP_MODEL_FEATURES,
    US_OWNERSHIP_MODEL_FEATURES,
)

# Imported rather than re-declared. This module writes the promotion evidence
# that `artifact_promotion` verifies on every model load, and both name the
# market in it. A byte-identical copy lived here until the 2026-08-17 audit; if
# the two spellings ever drifted, training would stamp a market string the
# runtime gate resolves differently, and the mismatch would surface as a
# withheld model rather than as an error pointing at its cause.
from investment_research.analysis.fundamental.artifact_promotion import (
    normalize_phase_market,
)


SHARED_PRICE_FEATURES = (
    "price_close",
    "price_momentum_1m",
    "price_momentum_3m",
    "price_momentum_6m",
    "price_momentum_9m",
    "price_momentum_12m",
    "price_volatility_1m",
    "price_volatility_3m",
    "price_volatility_6m",
    "price_volatility_12m",
    "price_drawdown_6m",
    "price_drawdown_12m",
    "price_to_50dma",
    "price_52w_high_gap",
    "price_52w_low_gap",
    "price_to_200dma",
    "avg_volume_3m",
    "volume_trend_1m_12m",
)

US_REGIME_FEATURES = (
    "regime_spy_3m_return",
    "regime_spy_12m_return",
    "regime_spy_price_to_200dma",
    "regime_vix_level",
    "regime_vix_3m_change",
    "regime_yield_curve_10y2y",
    "regime_fed_funds_rate",
    "regime_fed_funds_12m_change",
)


# The Phase 6 common core is semantic: both markets target these factor
# families, while an individual market can keep disclosure- or venue-specific
# extensions. Keeping the mapping explicit makes contract drift reviewable.
PHASE6_COMMON_FACTOR_FAMILIES: dict[str, tuple[str, ...]] = {
    "size": ("market_cap",),
    "profitability_quality": (
        "roe",
        "roa",
        "roic",
        "operating_margin",
        "gross_margin",
        "fcf_conversion",
        "ocf_ebitda",
        "alpha_quality_growth",
        "alpha_earnings_quality",
        "alpha_roic_spread",
        "alpha_margin_quality",
    ),
    "growth": (
        "revenue_cagr",
        "revenue_accel",
        "eps_growth",
        "fcf_growth",
        "alpha_efficient_growth",
        "alpha_fcf_momentum",
    ),
    "investment": (
        "total_asset_growth",
        "capex_intensity",
        "shares_outstanding_change",
    ),
    "balance_sheet_safety": (
        "debt_to_equity",
        "current_ratio",
        "net_debt_ebitda",
        "interest_coverage",
        "alpha_balance_sheet",
    ),
    "valuation": (
        "pe_ratio",
        "pb_ratio",
        "ev_ebitda",
        "price_to_fcf",
        "peg_ratio",
        "alpha_value_quality",
    ),
    "earnings_quality_and_distress": (
        "accruals",
        "piotroski_f_score",
        "altman_z",
    ),
    "shareholder_yield": ("dividend_yield", "buyback_yield"),
    "momentum": (
        "price_momentum_1m",
        "price_momentum_3m",
        "price_momentum_6m",
        "price_momentum_9m",
        "price_momentum_12m",
    ),
    "low_volatility_and_drawdown": (
        "price_volatility_1m",
        "price_volatility_3m",
        "price_volatility_6m",
        "price_volatility_12m",
        "price_drawdown_6m",
        "price_drawdown_12m",
    ),
    "trend_positioning": (
        "price_close",
        "price_to_50dma",
        "price_to_200dma",
        "price_52w_high_gap",
        "price_52w_low_gap",
    ),
    "liquidity": ("avg_volume_3m", "volume_trend_1m_12m"),
}

PHASE6_COMMON_OWNERSHIP_FACTOR_FAMILIES: dict[str, tuple[str, ...]] = {
    "institutional_ownership": COMMON_OWNERSHIP_MODEL_FEATURES,
}

PHASE6_MARKET_EXTENSION_FAMILIES: dict[str, dict[str, tuple[str, ...]]] = {
    "INDIA": {
        "delivery_liquidity": ("avg_delivery_qty_3m", "avg_delivery_pct_3m"),
    },
    "US": {
        "market_regime": US_REGIME_FEATURES,
    },
}

PHASE6_MARKET_OWNERSHIP_EXTENSION_FAMILIES: dict[str, dict[str, tuple[str, ...]]] = {
    "INDIA": {
        "promoter_ownership": INDIA_OWNERSHIP_MODEL_FEATURES[:4],
        "domestic_and_foreign_ownership": INDIA_OWNERSHIP_MODEL_FEATURES[4:11],
        "bulk_deal_flow": INDIA_OWNERSHIP_MODEL_FEATURES[11:],
    },
    "US": {
        "insider_activity": US_OWNERSHIP_MODEL_FEATURES[:1],
        "institutional_13f_flow": US_OWNERSHIP_MODEL_FEATURES[1:],
    },
}


def _dedupe(values):
    return tuple(dict.fromkeys(str(value) for value in values))


def _family_columns(families: Mapping[str, tuple[str, ...]]) -> tuple[str, ...]:
    return _dedupe(feature for columns in families.values() for feature in columns)


def _phase6_peer_relative_features() -> tuple[str, ...]:
    bases = _dedupe((*RAW_FACTOR_FEATURES, *INDIA_PRICE_SECTOR_FEATURES))
    return _dedupe(
        (
            *(f"{feature}_sector_percentile" for feature in bases),
            *(f"{feature}_sector_zscore" for feature in bases),
        )
    )


@dataclass(frozen=True)
class Phase6MarketContract:
    """One market's semantic Phase 6 contract.

    The common-family names are shared, but ownership disclosure columns are
    intentionally allowed to differ. Market extensions remain first-class
    rather than being forced into artificial cross-market column parity.
    """

    market: str
    common_factor_families: Mapping[str, tuple[str, ...]]
    market_extension_families: Mapping[str, tuple[str, ...]]
    ownership_included: bool

    @property
    def feature_columns(self) -> tuple[str, ...]:
        return _dedupe(
            (
                *_family_columns(self.common_factor_families),
                *_family_columns(self.market_extension_families),
            )
        )


def phase6_market_contract(
    market: str,
    *,
    include_ownership: bool = False,
) -> Phase6MarketContract:
    """Return the semantic common core plus one market's extensions."""

    normalized_market = normalize_phase_market(market)
    common = dict(PHASE6_COMMON_FACTOR_FAMILIES)
    common["peer_relative"] = _phase6_peer_relative_features()
    extensions = dict(PHASE6_MARKET_EXTENSION_FAMILIES[normalized_market])
    if include_ownership:
        common.update(PHASE6_COMMON_OWNERSHIP_FACTOR_FAMILIES)
        extensions.update(PHASE6_MARKET_OWNERSHIP_EXTENSION_FAMILIES[normalized_market])
    return Phase6MarketContract(
        market=normalized_market,
        common_factor_families=common,
        market_extension_families=extensions,
        ownership_included=include_ownership,
    )


def phase_feature_columns(
    phase: int,
    market: str,
    *,
    include_ownership: bool | None = None,
) -> tuple[str, ...]:
    """Return the explicit retraining whitelist for an experimental phase."""

    if phase not in {4, 5, 6}:
        raise ValueError("Only proposal Phases 4, 5, and 6 have defined feature contracts")
    normalized_market = normalize_phase_market(market)
    if phase == 6:
        return phase6_market_contract(
            normalized_market,
            include_ownership=bool(include_ownership),
        ).feature_columns
    if phase == 4 and include_ownership:
        raise ValueError("Phase 4 does not include ownership model features")
    if phase == 5 and include_ownership is False:
        raise ValueError("Phase 5 always includes ownership model features")
    base = _dedupe((*RAW_FACTOR_FEATURES, *SHARED_PRICE_FEATURES))
    relative_bases = _dedupe((*RAW_FACTOR_FEATURES, *INDIA_PRICE_SECTOR_FEATURES))
    columns = [*base]
    columns.extend(f"{feature}_sector_percentile" for feature in relative_bases)
    columns.extend(f"{feature}_sector_zscore" for feature in relative_bases)
    if normalized_market == "INDIA":
        columns.extend(("avg_delivery_qty_3m", "avg_delivery_pct_3m"))
    else:
        # Phase 4 adds price factors to the US contract; it does not remove the
        # eight regime inputs already present in the promoted US model.
        columns.extend(US_REGIME_FEATURES)
    if phase >= 5:
        columns.extend(OWNERSHIP_MODEL_FEATURES)
    return _dedupe(columns)


@dataclass(frozen=True)
class PhasePanelValidation:
    phase: int
    market: str
    rows: int
    feature_count: int
    missing_features: tuple[str, ...]
    non_numeric_features: tuple[str, ...]
    lookahead_rows: dict[str, int]
    availability_coverage: dict[str, float]
    duplicate_query_ticker_rows: int
    mean_feature_coverage: float
    errors: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_phase_panel(
    frame: pd.DataFrame,
    *,
    phase: int,
    market: str,
    include_ownership: bool | None = None,
) -> PhasePanelValidation:
    """Validate structure and all availability timestamps before retraining."""

    normalized_market = normalize_phase_market(market)
    columns = phase_feature_columns(
        phase,
        normalized_market,
        include_ownership=include_ownership,
    )
    missing = tuple(column for column in columns if column not in frame.columns)
    non_numeric = tuple(
        column
        for column in columns
        if column in frame.columns and not pd.api.types.is_numeric_dtype(frame[column])
    )
    lookahead: dict[str, int] = {}
    availability_coverage: dict[str, float] = {}
    if "rebalance_date" not in frame.columns:
        lookahead["rebalance_date_missing"] = int(len(frame))
    else:
        decision = pd.to_datetime(frame["rebalance_date"], errors="coerce")
        for lineage in (
            "price_feature_as_of_date",
            "price_as_of_date",
            "fundamental_available_at",
            "ownership_available_at",
            "membership_available_at",
            "sector_available_at",
        ):
            if lineage not in frame.columns:
                continue
            available = pd.to_datetime(frame[lineage], errors="coerce")
            availability_coverage[lineage] = (
                float(available.notna().mean()) if len(frame) else 0.0
            )
            lookahead[lineage] = int((available.notna() & decision.notna() & available.gt(decision)).sum())

    present = [column for column in columns if column in frame.columns]
    coverage = (
        float(frame[present].notna().mean(axis=1).mean())
        if present and not frame.empty
        else 0.0
    )
    errors = []
    if frame.empty:
        errors.append("phase panel is empty")
    if missing:
        errors.append(f"missing phase-{phase} features: {list(missing)}")
    if non_numeric:
        errors.append(f"non-numeric phase-{phase} features: {list(non_numeric)}")
    leaking = {column: count for column, count in lookahead.items() if count > 0}
    if leaking:
        errors.append(f"point-in-time lookahead detected: {leaking}")

    required_lineage = ["price_feature_as_of_date", "fundamental_available_at"]
    if normalized_market == "INDIA":
        required_lineage.extend(("membership_available_at", "sector_available_at"))
    ownership_required = phase == 5 or (phase == 6 and bool(include_ownership))
    if ownership_required:
        required_lineage.append("ownership_available_at")
    for lineage in required_lineage:
        if lineage not in frame.columns:
            errors.append(f"phase-{phase} panel is missing {lineage} lineage")
        elif availability_coverage.get(lineage, 0.0) <= 0.0:
            errors.append(f"phase-{phase} panel has zero {lineage} coverage")

    duplicate_rows = 0
    if {"query_id", "ticker"}.issubset(frame.columns):
        duplicate_rows = int(frame.duplicated(subset=["query_id", "ticker"]).sum())
        if duplicate_rows:
            errors.append(f"duplicate query_id/ticker rows: {duplicate_rows}")
    else:
        errors.append("phase panel must contain query_id and ticker")

    if ownership_required and "ownership_evidence_available" in frame.columns:
        evidence = pd.to_numeric(frame["ownership_evidence_available"], errors="coerce")
        if not evidence.fillna(0.0).gt(0.0).any():
            errors.append(f"phase-{phase} panel has zero point-in-time ownership evidence")
        if "ownership_available_at" in frame.columns:
            owned_without_lineage = evidence.fillna(0.0).gt(0.0) & pd.to_datetime(
                frame["ownership_available_at"], errors="coerce"
            ).isna()
            if owned_without_lineage.any():
                errors.append(
                    f"phase-{phase} panel has ownership evidence without availability lineage: "
                    f"{int(owned_without_lineage.sum())} rows"
                )
    return PhasePanelValidation(
        phase=phase,
        market=normalized_market,
        rows=int(len(frame)),
        feature_count=len(columns),
        missing_features=missing,
        non_numeric_features=non_numeric,
        lookahead_rows=lookahead,
        availability_coverage=availability_coverage,
        duplicate_query_ticker_rows=duplicate_rows,
        mean_feature_coverage=coverage,
        errors=tuple(errors),
    )
