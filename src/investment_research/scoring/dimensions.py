"""Scoring policy: dimension weights, metric membership, and eligibility gates.

This is analytical policy that changes the published score, not deployment
configuration. It previously lived in `config/fundamental.py`, next to
storage settings, which put it outside the version-bump discipline that governs
`fundamental-rank-v3`.

Every value here is frozen by that policy version and by the release policy.
Changing one changes published scores and requires promotion evidence — see
`contracts/versions.py`.
"""

from __future__ import annotations

# Weights sum to 1.00. Frozen by fundamental-rank-v3.
DIMENSION_WEIGHTS = {
    "quality": 0.25,
    "growth": 0.20,
    "safety": 0.20,
    "valuation": 0.15,
    "investment": 0.20,
}

DIMENSION_METRICS = {
    "quality": [
        "roe",
        "operating_margin",
        "fcf_conversion",
        "ocf_to_ebitda",
        "accruals",
        "piotroski_f_score",
    ],
    # Revenue acceleration remains display-only. The available PIT validation
    # panel has just 37 labelled observations, so it cannot retain score weight
    # until coverage and walk-forward rank-IC gates pass.
    "growth": ["revenue_cagr_3y", "fcf_cagr_3y"],
    "safety": ["debt_to_equity", "current_ratio", "net_debt_to_ebitda", "altman_z"],
    "valuation": ["price_to_fcf", "pe_ratio", "pb_ratio", "dividend_yield", "buyback_yield"],
    "investment": ["total_asset_growth", "capex_intensity", "shares_outstanding_change"],
}

DISPLAY_ONLY_METRICS = {
    "revenue_acceleration": (
        "Display-only: PIT historical validation coverage is insufficient "
        "(37 labelled observations)."
    ),
}

LOWER_IS_BETTER_METRICS = {
    "debt_to_equity",
    "net_debt_to_ebitda",
    "price_to_fcf",
    "pe_ratio",
    "pb_ratio",
    "accruals",
    "total_asset_growth",
    "capex_intensity",
    "shares_outstanding_change",
}

CORE_FIELDS = [
    "latest_revenue",
    "latest_operating_income",
    "latest_net_income",
    "latest_free_cash_flow",
    "latest_operating_cash_flow",
    "latest_total_debt",
    "latest_cash",
    "latest_equity",
    "latest_current_assets",
    "latest_current_liabilities",
    "market_cap",
]

MIN_ANNUAL_REVENUE_POINTS = 3

MAX_CORE_MISSING_RATIO = 0.35

MIN_SECTOR_PEER_COUNT = 5

MIN_DIMENSION_METRIC_RATIO = 0.5

__all__ = [
    "CORE_FIELDS",
    "DIMENSION_METRICS",
    "DIMENSION_WEIGHTS",
    "DISPLAY_ONLY_METRICS",
    "LOWER_IS_BETTER_METRICS",
    "MAX_CORE_MISSING_RATIO",
    "MIN_ANNUAL_REVENUE_POINTS",
    "MIN_DIMENSION_METRIC_RATIO",
    "MIN_SECTOR_PEER_COUNT",
]
