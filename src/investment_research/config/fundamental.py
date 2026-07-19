"""Configuration constants for the prototype stock research system."""

MARKET_BENCHMARKS = {
    "US": "^GSPC",
    "INDIA": "^NSEI",
}

MIN_ANNUAL_REVENUE_POINTS = 3
MAX_CORE_MISSING_RATIO = 0.35
MIN_SECTOR_PEER_COUNT = 5
MIN_DIMENSION_METRIC_RATIO = 0.5

DIMENSION_WEIGHTS = {
    "quality": 0.35,
    "growth": 0.25,
    "safety": 0.25,
    "valuation": 0.15,
}

DIMENSION_METRICS = {
    "quality": ["roe", "operating_margin", "fcf_conversion", "ocf_to_ebitda"],
    "growth": ["revenue_cagr_3y", "fcf_cagr_3y", "revenue_acceleration"],
    "safety": ["debt_to_equity", "current_ratio", "net_debt_to_ebitda"],
    "valuation": ["price_to_fcf", "pe_ratio", "pb_ratio"],
}

LOWER_IS_BETTER_METRICS = {
    "debt_to_equity",
    "net_debt_to_ebitda",
    "price_to_fcf",
    "pe_ratio",
    "pb_ratio",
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

RANK_LABELS = (
    (65.0, "STRONG BUY"),
    (50.0, "BUY"),
    (35.0, "HOLD"),
    (0.0, "AVOID"),
)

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
}

