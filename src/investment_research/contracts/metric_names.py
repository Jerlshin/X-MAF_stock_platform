"""Human-readable metric labels.

**Not presentation-only, despite where this used to live.** The fundamental
explanation engine writes these strings into `EvidencePoint.metric`, so they
travel into `FundamentalAgentOutput.evidence`, into the run manifest, and into
the committed replay corpus — `runtime/manifests/*.json` contains
"FCF Conversion" and "Debt / Equity" as stored data. Renaming an entry changes
a persisted contract, not just report wording, and the manifests written before
the rename would no longer match the ones written after.

That makes it a cross-boundary vocabulary rather than a renderer detail, which
is why it sits in `contracts/`: `analysis/fundamental/explanation_engine.py`
produces it and `reporting/terminology.py` consumes it, and the analysis layer
should not have to import the presentation layer to name a metric.

Changing a value here still never changes a *score*.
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
