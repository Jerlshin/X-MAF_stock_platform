"""Compose raw fundamental metrics into the model's alpha factors.

NaN propagation is intentional and load-bearing: XGBoost handles missing values
natively, so a factor that cannot be computed stays missing rather than being
filled with a zero that reads as a real, neutral observation. The `safe_*`
helpers exist to keep that property through multiplication and division.

Lived in the dataset builder; used identically by the historical panel build
and by live scoring, so it belongs below both.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def build_alpha_factors(row: dict) -> dict:
    """
    Compute composite alpha factors from raw fundamental metrics.
    These are the features that go into XGBoost LambdaMART.
    NaN propagation is intentional — XGBoost handles NaN natively.
    """
    def s(key):
        v = row.get(key, np.nan)
        return float(v) if pd.notna(v) else np.nan

    def safe_mul(*vals):
        if any(np.isnan(v) for v in vals):
            return np.nan
        return np.prod(vals)

    def safe_div(a, b):
        if np.isnan(a) or np.isnan(b) or b == 0:
            return np.nan
        return a / b

    # ── Raw features (direct pass-through) ───────────────────────────────
    raw = {
        "roe":                s("roe"),
        "roa":                s("roa"),
        "roic":               s("roic"),
        "operating_margin":   s("operating_margin"),
        "gross_margin":       s("gross_margin"),
        "fcf_conversion":     s("fcf_conversion"),
        "ocf_ebitda":         s("ocf_ebitda"),
        "revenue_cagr":       s("revenue_cagr"),
        "revenue_accel":      s("revenue_acceleration"),
        "eps_growth":         s("eps_growth"),
        "fcf_growth":         s("fcf_growth"),
        "debt_to_equity":     s("debt_to_equity"),
        "current_ratio":      s("current_ratio"),
        "net_debt_ebitda":    s("net_debt_ebitda"),
        "interest_coverage":  s("interest_coverage"),
        "pe_ratio":           s("pe_ratio"),
        "pb_ratio":           s("pb_ratio"),
        "ev_ebitda":          s("ev_ebitda"),
        "price_to_fcf":       s("price_to_fcf"),
        "peg_ratio":          s("peg_ratio"),
        "total_asset_growth": s("total_asset_growth"),
        "capex_intensity":    s("capex_intensity"),
        "accruals":           s("accruals"),
        "shares_outstanding_change": s("shares_outstanding_change"),
        "dividend_yield":     s("dividend_yield"),
        "buyback_yield":      s("buyback_yield"),
        "piotroski_f_score":  s("piotroski_f_score"),
        "altman_z":           s("altman_z"),
    }

    # ── Composite alpha factors ───────────────────────────────────────────
    alpha = {
        # Quality × Growth × FCF reality check
        "alpha_quality_growth":       safe_mul(s("roe"), s("fcf_conversion"),
                                               max(s("revenue_cagr"), -1)),

        # Earnings quality: are profits backed by real cash?
        "alpha_earnings_quality":     safe_mul(s("fcf_conversion"), s("ocf_ebitda")),

        # Growth efficiency: growing without excessive leverage
        "alpha_efficient_growth":     safe_div(s("revenue_cagr"),
                                               max(s("debt_to_equity"), 0.01)),

        # Quality business at a reasonable price
        "alpha_value_quality":        safe_div(s("roe"), max(s("peg_ratio"), 0.01)),

        # Balance sheet resilience
        "alpha_balance_sheet":        safe_div(
            safe_mul(s("current_ratio"), max(s("interest_coverage"), 0)),
            max(s("net_debt_ebitda"), 0.01)
        ),

        # FCF yield adjusted for growth momentum
        "alpha_fcf_momentum":         safe_div(
            1.0, max(s("price_to_fcf"), 0.01)
        ) * (1 + max(s("revenue_acceleration"), 0)),

        # Capital efficiency: ROIC vs. leverage cost
        "alpha_roic_spread":          safe_div(s("roic"), max(s("debt_to_equity"), 0.1)),

        # Profitability ladder: quality of the entire P&L
        "alpha_margin_quality":       safe_mul(s("gross_margin"), s("operating_margin")),
    }

    return {**raw, **alpha}

