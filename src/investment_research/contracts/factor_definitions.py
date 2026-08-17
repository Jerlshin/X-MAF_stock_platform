"""Shared, conservative definitions for statement-derived long-horizon factors.

The functions here define what the ``derived_metrics`` of a
:class:`~investment_research.contracts.fundamentals.FundamentalSnapshot` *mean*,
so they are a contract rather than a store concern: the FMP provider
(`data/acquisition`), the snapshot ingestion service (`data/snapshots`), the
live feature builders (`analysis/fundamental`), and the training dataset builder
(`research/datasets`) all feed the same period maps into
:func:`derive_statement_factors`. A formula that differed between any two of
those callers would put a different number behind the same field name; keeping
one definition in `contracts/` is what prevents that. It lived under
`data/snapshots/`, which forced three layers to import a store package to reach
a pure formula.

The module is deliberately source-agnostic and performs no I/O.

Missing inputs produce ``None`` rather than a partial or silently imputed
factor.  Piotroski F-score and Altman Z are also suppressed for financial
companies because their balance-sheet structure makes the standard formulas
misleading.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Mapping


PHASE1_FACTOR_NAMES = (
    "total_asset_growth",
    "capex_intensity",
    "accruals",
    "shares_outstanding_change",
    "dividend_yield",
    "buyback_yield",
    "piotroski_f_score",
    "altman_z",
)

FINANCIAL_SECTOR_TOKENS = frozenset(
    {
        "bank",
        "banks",
        "banking",
        "financial",
        "financials",
        "financial services",
        "insurance",
        "nbfc",
        "real estate",
        "realty",
        "reit",
    }
)


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        return None
    return parsed


def safe_divide(numerator: Any, denominator: Any) -> float | None:
    """Divide finite numeric values, rejecting zero denominators."""

    top = _number(numerator)
    bottom = _number(denominator)
    if top is None or bottom is None or bottom == 0:
        return None
    return top / bottom


def signed_growth(current: Any, previous: Any) -> float | None:
    """Return signed growth using ``abs(previous)`` as the denominator."""

    current_value = _number(current)
    previous_value = _number(previous)
    if current_value is None or previous_value is None or previous_value == 0:
        return None
    return (current_value - previous_value) / abs(previous_value)


def _period_key(value: Any) -> tuple[int, str]:
    if isinstance(value, datetime):
        return (value.date().toordinal(), str(value))
    if isinstance(value, date):
        return (value.toordinal(), str(value))
    text = str(value or "")
    try:
        return (datetime.fromisoformat(text[:10]).date().toordinal(), text)
    except (TypeError, ValueError):
        return (0, text)


def period_values(period_map: Any) -> list[float | None]:
    """Return newest-to-oldest values from a statement period mapping."""

    if not isinstance(period_map, Mapping):
        return []
    ordered = sorted(period_map.items(), key=lambda item: _period_key(item[0]), reverse=True)
    return [_number(value) for _period, value in ordered]


def _pair(derived: Mapping[str, Any], key: str) -> tuple[float | None, float | None]:
    values = period_values(derived.get(key, {}))
    current = values[0] if values else None
    previous = values[1] if len(values) > 1 else None
    return current, previous


def _is_financial_sector(sector: str | None) -> bool:
    normalized = str(sector or "").strip().lower()
    return any(token == normalized or token in normalized for token in FINANCIAL_SECTOR_TOKENS)


def _all_present(*values: Any) -> bool:
    return all(_number(value) is not None for value in values)


def _piotroski_score(derived: Mapping[str, Any]) -> int | None:
    assets, prev_assets = _pair(derived, "annual_total_assets")
    net_income, prev_net_income = _pair(derived, "annual_net_income")
    ocf, _prev_ocf = _pair(derived, "annual_operating_cash_flow")
    debt, prev_debt = _pair(derived, "annual_total_debt")
    current_assets, prev_current_assets = _pair(derived, "annual_current_assets")
    current_liabilities, prev_current_liabilities = _pair(derived, "annual_current_liabilities")
    shares, prev_shares = _pair(derived, "annual_shares_outstanding")
    gross_profit, prev_gross_profit = _pair(derived, "annual_gross_profit")
    revenue, prev_revenue = _pair(derived, "annual_revenue")

    required = (
        assets,
        prev_assets,
        net_income,
        prev_net_income,
        ocf,
        debt,
        prev_debt,
        current_assets,
        prev_current_assets,
        current_liabilities,
        prev_current_liabilities,
        shares,
        prev_shares,
        gross_profit,
        prev_gross_profit,
        revenue,
        prev_revenue,
    )
    if not _all_present(*required) or assets == 0 or prev_assets == 0:
        return None

    roa = safe_divide(net_income, assets)
    prev_roa = safe_divide(prev_net_income, prev_assets)
    leverage = safe_divide(debt, assets)
    prev_leverage = safe_divide(prev_debt, prev_assets)
    current_ratio = safe_divide(current_assets, current_liabilities)
    prev_current_ratio = safe_divide(prev_current_assets, prev_current_liabilities)
    gross_margin = safe_divide(gross_profit, revenue)
    prev_gross_margin = safe_divide(prev_gross_profit, prev_revenue)
    turnover = safe_divide(revenue, assets)
    prev_turnover = safe_divide(prev_revenue, prev_assets)
    components = (
        roa is not None and roa > 0,
        ocf is not None and ocf > 0,
        roa is not None and prev_roa is not None and roa > prev_roa,
        ocf is not None and net_income is not None and ocf > net_income,
        leverage is not None and prev_leverage is not None and leverage < prev_leverage,
        current_ratio is not None
        and prev_current_ratio is not None
        and current_ratio > prev_current_ratio,
        shares is not None and prev_shares is not None and shares <= prev_shares,
        gross_margin is not None
        and prev_gross_margin is not None
        and gross_margin > prev_gross_margin,
        turnover is not None and prev_turnover is not None and turnover > prev_turnover,
    )
    return sum(bool(component) for component in components)


def _altman_z(derived: Mapping[str, Any]) -> float | None:
    assets, _ = _pair(derived, "annual_total_assets")
    liabilities, _ = _pair(derived, "annual_total_liabilities")
    current_assets, _ = _pair(derived, "annual_current_assets")
    current_liabilities, _ = _pair(derived, "annual_current_liabilities")
    retained_earnings, _ = _pair(derived, "annual_retained_earnings")
    operating_income, _ = _pair(derived, "annual_operating_income")
    revenue, _ = _pair(derived, "annual_revenue")
    market_cap = _number(derived.get("market_cap"))
    if not _all_present(
        assets,
        liabilities,
        current_assets,
        current_liabilities,
        retained_earnings,
        operating_income,
        revenue,
        market_cap,
    ) or assets is None or liabilities is None or assets <= 0 or liabilities <= 0:
        return None

    working_capital = float(current_assets) - float(current_liabilities)
    return (
        1.2 * float(working_capital / assets)
        + 1.4 * float(retained_earnings / assets)
        + 3.3 * float(operating_income / assets)
        + 0.6 * float(market_cap / liabilities)
        + float(revenue / assets)
    )


def derive_statement_factors(
    derived: Mapping[str, Any],
    *,
    sector: str | None = None,
) -> dict[str, Any]:
    """Derive Phase-1 factors from normalized annual statement period maps.

    The caller supplies data that was available at its own decision timestamp;
    this function performs no retrieval and therefore cannot weaken PIT joins.
    """

    assets, prev_assets = _pair(derived, "annual_total_assets")
    capex, _ = _pair(derived, "annual_capex")
    revenue, _ = _pair(derived, "annual_revenue")
    net_income, _ = _pair(derived, "annual_net_income")
    ocf, _ = _pair(derived, "annual_operating_cash_flow")
    shares, prev_shares = _pair(derived, "annual_shares_outstanding")
    dividends, _ = _pair(derived, "annual_dividends_paid")
    repurchases, _ = _pair(derived, "annual_stock_repurchases")
    issuance, _ = _pair(derived, "annual_stock_issuance")
    market_cap = _number(derived.get("market_cap"))

    average_assets = None
    if assets is not None and prev_assets is not None:
        average_assets = (abs(assets) + abs(prev_assets)) / 2.0

    financial_sector = _is_financial_sector(sector)
    piotroski = None if financial_sector else _piotroski_score(derived)
    altman = None if financial_sector else _altman_z(derived)

    buyback_yield = None
    if market_cap is not None and market_cap > 0 and (repurchases is not None or issuance is not None):
        repurchase_magnitude = abs(repurchases) if repurchases is not None else 0.0
        issuance_magnitude = abs(issuance) if issuance is not None else 0.0
        buyback_yield = (repurchase_magnitude - issuance_magnitude) / market_cap

    warnings: list[str] = []
    if financial_sector:
        warnings.append("Piotroski F-score and Altman Z are suppressed for financial-sector balance sheets.")

    return {
        "total_asset_growth": signed_growth(assets, prev_assets),
        "capex_intensity": safe_divide(abs(capex) if capex is not None else None, abs(revenue) if revenue else None),
        "accruals": safe_divide(
            (net_income - ocf) if net_income is not None and ocf is not None else None,
            average_assets,
        ),
        "shares_outstanding_change": signed_growth(shares, prev_shares),
        "dividend_yield": safe_divide(
            abs(dividends) if dividends is not None else None,
            market_cap if market_cap is not None and market_cap > 0 else None,
        ),
        "buyback_yield": buyback_yield,
        "piotroski_f_score": piotroski,
        "altman_z": altman,
        "piotroski_f_score_eligible": not financial_sector,
        "altman_z_eligible": not financial_sector,
        "factor_warnings": warnings,
    }

