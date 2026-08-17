"""Build raw factor metrics from derived fundamental snapshots."""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional

from investment_research.analysis.fundamental.dimensions import DISPLAY_ONLY_METRICS
from investment_research.contracts.factor_definitions import derive_statement_factors
from investment_research.contracts.fundamentals import FundamentalSnapshot


MIN_ACCELERATION_BASE_RATIO = 0.05


def _series_values(period_map: Dict[str, Any]) -> List[float]:
    """Return finite annual values newest first, independent of dict order."""

    values = []
    for _period, value in sorted(
        period_map.items(),
        key=lambda item: str(item[0]),
        reverse=True,
    ):
        if isinstance(value, (int, float)) and math.isfinite(float(value)):
            values.append(float(value))
    return values


def _safe_divide(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    if numerator is None or denominator in (None, 0):
        return None
    return numerator / denominator


def _cagr(values: List[float]) -> Optional[float]:
    if len(values) < 3:
        return None
    start = values[-1]
    end = values[0]
    periods = len(values) - 1
    if start <= 0 or end <= 0 or periods <= 0:
        return None
    return (end / start) ** (1.0 / periods) - 1.0


def _acceleration(values: List[float]) -> tuple[Optional[float], str]:
    if len(values) < 3:
        return None, "Revenue acceleration requires three ordered annual observations."
    current, previous, older = values[0], values[1], values[2]
    scale = max(abs(current), abs(previous), abs(older))
    if scale <= 0:
        return None, "Revenue acceleration is unavailable for a zero revenue base."
    if min(abs(previous), abs(older)) < scale * MIN_ACCELERATION_BASE_RATIO:
        return None, "Revenue acceleration is suppressed because the comparison base is too small."
    recent_growth = (current - previous) / abs(previous)
    prior_growth = (previous - older) / abs(older)
    result = recent_growth - prior_growth
    if not math.isfinite(result):
        return None, "Revenue acceleration produced a non-finite value."
    return result, ""


def build_feature_row(snapshot: FundamentalSnapshot) -> Dict[str, Any]:
    derived = snapshot.derived_metrics
    statement_factors = derive_statement_factors(derived, sector=snapshot.sector)
    revenue_series = _series_values(derived.get("annual_revenue", {}))
    operating_income_series = _series_values(derived.get("annual_operating_income", {}))
    net_income_series = _series_values(derived.get("annual_net_income", {}))
    ebitda_series = _series_values(derived.get("annual_ebitda", {}))
    fcf_series = _series_values(derived.get("annual_free_cash_flow", {}))
    ocf_series = _series_values(derived.get("annual_operating_cash_flow", {}))
    debt_series = _series_values(derived.get("annual_total_debt", {}))
    revenue_acceleration, acceleration_reason = _acceleration(revenue_series)

    latest_revenue = derived.get("latest_revenue")
    latest_operating_income = derived.get("latest_operating_income")
    latest_net_income = derived.get("latest_net_income")
    latest_ebitda = derived.get("latest_ebitda")
    latest_free_cash_flow = derived.get("latest_free_cash_flow")
    latest_operating_cash_flow = derived.get("latest_operating_cash_flow")
    latest_total_debt = derived.get("latest_total_debt")
    latest_cash = derived.get("latest_cash")
    latest_equity = derived.get("latest_equity")
    latest_current_assets = derived.get("latest_current_assets")
    latest_current_liabilities = derived.get("latest_current_liabilities")
    market_cap = derived.get("market_cap")

    pe_ratio = _safe_divide(market_cap, latest_net_income) or derived.get("pe_ratio_fallback")
    pb_ratio = _safe_divide(market_cap, latest_equity) or derived.get("pb_ratio_fallback")

    roe = _safe_divide(latest_net_income, latest_equity)
    if roe is None:
        roe = derived.get("roe_fallback")
    debt_to_equity = _safe_divide(latest_total_debt, latest_equity)
    if debt_to_equity is None:
        debt_to_equity = derived.get("debt_to_equity_fallback")

    key_metrics = {
        "roe": roe,
        "operating_margin": _safe_divide(latest_operating_income, latest_revenue),
        "fcf_conversion": _safe_divide(latest_free_cash_flow, latest_net_income),
        "revenue_cagr_3y": _cagr(revenue_series),
        "debt_to_equity": debt_to_equity,
        "current_ratio": _safe_divide(latest_current_assets, latest_current_liabilities),
        "price_to_fcf": _safe_divide(market_cap, latest_free_cash_flow),
        "pe_ratio": pe_ratio,
        "pb_ratio": pb_ratio,
        **{name: statement_factors.get(name) for name in (
            "total_asset_growth",
            "capex_intensity",
            "accruals",
            "shares_outstanding_change",
            "dividend_yield",
            "buyback_yield",
            "piotroski_f_score",
            "altman_z",
        )},
    }

    return {
        "ticker": snapshot.ticker,
        "market": snapshot.market,
        "currency": snapshot.currency,
        "sector": snapshot.sector or "UNKNOWN",
        "industry": snapshot.industry or "UNKNOWN",
        "as_of_date": snapshot.as_of_date,
        "fiscal_period_end": snapshot.fiscal_period_end,
        "eligibility_status": snapshot.eligibility_status,
        "eligibility_reasons": list(snapshot.eligibility_reasons),
        "missing_fields": list(snapshot.missing_fields),
        "data_quality_score": snapshot.data_quality_score,
        "source_freshness": dict(snapshot.source_freshness),
        "roe": roe,
        "operating_margin": _safe_divide(latest_operating_income, latest_revenue),
        "fcf_conversion": _safe_divide(latest_free_cash_flow, latest_net_income),
        "ocf_to_ebitda": _safe_divide(latest_operating_cash_flow, latest_ebitda),
        "revenue_cagr_3y": _cagr(revenue_series),
        "fcf_cagr_3y": _cagr(fcf_series),
        "revenue_acceleration": revenue_acceleration,
        "debt_to_equity": debt_to_equity,
        "current_ratio": _safe_divide(latest_current_assets, latest_current_liabilities),
        "net_debt_to_ebitda": _safe_divide(
            None if latest_total_debt is None or latest_cash is None else latest_total_debt - latest_cash,
            latest_ebitda,
        ),
        "price_to_fcf": _safe_divide(market_cap, latest_free_cash_flow),
        "pe_ratio": pe_ratio,
        "pb_ratio": pb_ratio,
        **statement_factors,
        "latest_free_cash_flow": latest_free_cash_flow,
        "latest_total_debt": latest_total_debt,
        "market_cap": market_cap,
        "latest_revenue": latest_revenue,
        "latest_current_ratio": _safe_divide(latest_current_assets, latest_current_liabilities),
        "annual_free_cash_flow_values": fcf_series,
        "annual_total_debt_values": debt_series,
        "annual_revenue_values": revenue_series,
        "annual_operating_income_values": operating_income_series,
        "annual_net_income_values": net_income_series,
        "annual_ebitda_values": ebitda_series,
        "annual_operating_cash_flow_values": ocf_series,
        "key_metrics": key_metrics,
        "metric_units": {
            "revenue_acceleration": "percentage_points",
        },
        "metric_validity": {
            "revenue_acceleration": {
                "valid": revenue_acceleration is not None,
                "scoring_eligible": False,
                "reason": acceleration_reason or DISPLAY_ONLY_METRICS["revenue_acceleration"],
                "minimum_base_ratio": MIN_ACCELERATION_BASE_RATIO,
                "series_order": "newest_to_oldest",
            },
        },
    }


def build_feature_rows(snapshots: Iterable[FundamentalSnapshot]) -> List[Dict[str, Any]]:
    return [build_feature_row(snapshot) for snapshot in snapshots]
