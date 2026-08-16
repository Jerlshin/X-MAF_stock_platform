"""Human-readable metric labels.

Presentation only: renaming an entry changes report wording, never a score.
"""

from __future__ import annotations

METRIC_DISPLAY_NAMES = {
    "roe": "ROE",
    "operating_margin": "Operating Margin",
    "fcf_conversion": "FCF Conversion",
    "ocf_to_ebitda": "OCF / EBITDA",
    "revenue_cagr_3y": "Revenue CAGR (3Y)",
    "fcf_cagr_3y": "FCF CAGR (3Y)",
    "revenue_acceleration": "Revenue Acceleration",
    "debt_to_equity": "Debt / Equity",
    "current_ratio": "Current Ratio",
    "net_debt_to_ebitda": "Net Debt / EBITDA",
    "price_to_fcf": "Price / FCF",
    "pe_ratio": "P / E",
    "pb_ratio": "P / B",
    "total_asset_growth": "Total Asset Growth",
    "capex_intensity": "Capital Expenditure / Revenue",
    "accruals": "Accruals / Average Assets",
    "shares_outstanding_change": "Shares Outstanding Change",
    "dividend_yield": "Dividend Yield",
    "buyback_yield": "Net Buyback Yield",
    "piotroski_f_score": "Piotroski F-Score",
    "altman_z": "Altman Z-Score",
}

__all__ = ["METRIC_DISPLAY_NAMES"]
