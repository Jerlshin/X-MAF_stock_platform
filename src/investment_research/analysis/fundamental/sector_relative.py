"""Rank a company against its own sector, point in time.

An absolute margin means little across sectors; a bank and a software company
are not comparable on gross margin. Every factor here is therefore turned into
a percentile and a robust z-score computed **only within one
rebalance-date/market/sector group**, so the comparison is always
like-for-like.

Two rules make it fail closed. A group with fewer than `MIN_SECTOR_RELATIVE_
PEERS` members is left NaN rather than ranked — three companies produce a
percentile that looks authoritative and is noise. And the z-score is
median/MAD-based, not mean/std, so one outlier cannot drag a whole sector's
scores.

`LOWER_IS_BETTER_SECTOR_FEATURES` inverts direction for the factors where a
small value is the good one; getting that set wrong silently reverses a signal,
which is why it is declared beside the code that applies it.

This was defined inside the 4,300-line dataset builder, so live scoring
imported the training stack to rank a peer group.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


MIN_SECTOR_RELATIVE_PEERS = 5


RAW_FACTOR_FEATURES = [
    "market_cap",
    "roe",
    "roa",
    "roic",
    "operating_margin",
    "gross_margin",
    "fcf_conversion",
    "ocf_ebitda",
    "revenue_cagr",
    "revenue_accel",
    "eps_growth",
    "fcf_growth",
    "debt_to_equity",
    "current_ratio",
    "net_debt_ebitda",
    "interest_coverage",
    "pe_ratio",
    "pb_ratio",
    "ev_ebitda",
    "price_to_fcf",
    "peg_ratio",
    "alpha_quality_growth",
    "alpha_earnings_quality",
    "alpha_efficient_growth",
    "alpha_value_quality",
    "alpha_balance_sheet",
    "alpha_fcf_momentum",
    "alpha_roic_spread",
    "alpha_margin_quality",
    "total_asset_growth",
    "capex_intensity",
    "accruals",
    "shares_outstanding_change",
    "dividend_yield",
    "buyback_yield",
    "piotroski_f_score",
    "altman_z",
]


# The India LambdaMART artifact was trained on price/technical features plus
# their point-in-time sector ranks. Keep these in the same shared ranking
# helper used by historical builds and live inference.
INDIA_PRICE_SECTOR_FEATURES = [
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
    "price_to_200dma",
    "price_52w_high_gap",
    "price_52w_low_gap",
    "avg_volume_3m",
    "volume_trend_1m_12m",
]


LOWER_IS_BETTER_SECTOR_FEATURES = {
    "debt_to_equity",
    "net_debt_ebitda",
    "pe_ratio",
    "pb_ratio",
    "ev_ebitda",
    "price_to_fcf",
    "peg_ratio",
    "total_asset_growth",
    "capex_intensity",
    "accruals",
    "shares_outstanding_change",
}


def _available_factor_features(df: pd.DataFrame) -> list[str]:
    """Return base factor columns that should receive sector-relative versions."""
    candidates = (*RAW_FACTOR_FEATURES, *INDIA_PRICE_SECTOR_FEATURES)
    return [feature for feature in candidates if feature in df.columns]


def _robust_group_zscore(values: pd.Series) -> pd.Series:
    numeric = values.astype(float)
    median = numeric.median()
    mad = (numeric - median).abs().median()
    denom = mad * 1.4826
    centered = numeric - median
    if pd.isna(denom) or denom == 0:
        return centered.where(numeric.isna(), 0.0)
    return centered / denom


def add_sector_relative_features(
    df: pd.DataFrame,
    min_peers: int = MIN_SECTOR_RELATIVE_PEERS,
) -> pd.DataFrame:
    """
    Add point-in-time sector-relative percentiles and robust z-scores.

    Features are computed only within each rebalance-date/market/sector group.
    Small peer groups are left as NaN to avoid unstable rankings.
    """
    enriched = df.copy()
    group_cols = ["rebalance_date", "market", "sector"]
    factor_features = _available_factor_features(enriched)
    if not factor_features:
        return enriched

    derived_columns: dict[str, pd.Series] = {}
    grouped = list(enriched.groupby(group_cols, sort=False))
    for feature in factor_features:
        percentile_col = f"{feature}_sector_percentile"
        zscore_col = f"{feature}_sector_zscore"
        percentile_values = pd.Series(np.nan, index=enriched.index, dtype=float)
        zscore_values = pd.Series(np.nan, index=enriched.index, dtype=float)

        ascending = feature not in LOWER_IS_BETTER_SECTOR_FEATURES
        for _, group in grouped:
            valid = group[feature].dropna()
            if len(valid) < min_peers:
                continue
            idx = group.index
            percentile_values.loc[idx] = group[feature].rank(
                method="average",
                pct=True,
                ascending=ascending,
            )
            zscore = _robust_group_zscore(group[feature])
            if feature in LOWER_IS_BETTER_SECTOR_FEATURES:
                zscore = -zscore
            zscore_values.loc[idx] = zscore
        derived_columns[percentile_col] = percentile_values
        derived_columns[zscore_col] = zscore_values
    return pd.concat([enriched, pd.DataFrame(derived_columns, index=enriched.index)], axis=1)

