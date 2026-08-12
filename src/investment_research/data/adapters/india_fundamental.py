"""Normalized India company rows to the existing FundamentalSnapshot contract."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable

from investment_research.data.fundamental.schemas import FundamentalSnapshot
from investment_research.data.store.repositories.company import CompanyRepository


_KEY = re.compile(r"[^a-z0-9]+")


def _norm(value: object) -> str:
    return _KEY.sub("", str(value or "").lower())


def _value(items: dict[str, Any], aliases: Iterable[str]) -> float | None:
    indexed = {_norm(key): value for key, value in items.items()}
    for alias in aliases:
        raw = indexed.get(_norm(alias))
        try:
            return float(raw) if raw is not None else None
        except (TypeError, ValueError):
            continue
    return None


SERIES = {
    "annual_revenue": ("TotalRevenue", "Revenue", "InterestIncomeBank", "NetSales"),
    "annual_operating_income": ("OperatingIncome", "NetInterestIncome", "OperatingProfit"),
    "annual_net_income": ("NetIncome", "NetIncomeAfterTaxes", "ProfitAfterTax"),
    "annual_ebitda": ("EBITDA", "Ebitda"),
    "annual_free_cash_flow": ("FreeCashFlow",),
    "annual_operating_cash_flow": ("CashfromOperatingActivities", "Cash from Operating Activity", "OperatingCashFlow"),
    "annual_total_debt": ("TotalDebt",),
    "annual_cash_and_equivalents": ("Cash", "CashDuefromBanks", "CashAndCashEquivalents"),
    "annual_equity": ("TotalEquity", "EquityCapital", "StockholdersEquity"),
    "annual_current_assets": ("CurrentAssets", "TotalCurrentAssets"),
    "annual_current_liabilities": ("CurrentLiabilities", "TotalCurrentLiabilities"),
    "annual_total_assets": ("TotalAssets",),
    "annual_total_liabilities": ("TotalLiabilities",),
    "annual_retained_earnings": ("RetainedEarnings", "RetainedEarnings(AccumulatedDeficit)"),
    "annual_shares_outstanding": ("TotalCommonSharesOutstanding", "CommonStockSharesOutstanding"),
    "annual_capex": ("CapitalExpenditures", "CapitalExpenditure"),
    "annual_dividends_paid": ("TotalCashDividendsPaid", "CashDividendsPaid"),
    "annual_stock_repurchases": ("RepurchaseOfStock", "RepurchaseOfCapitalStock"),
    "annual_stock_issuance": ("Issuance(Retirement)ofStockNet", "IssuanceOfStock"),
}


class IndiaFundamentalAdapter:
    def __init__(self, repository: CompanyRepository | None = None) -> None:
        self.repository = repository or CompanyRepository()

    def snapshot(self, ticker: str, *, known_by: datetime) -> FundamentalSnapshot | None:
        company = self.repository.latest_snapshot(ticker, known_by=known_by)
        financials = self.repository.financials(ticker, known_by=known_by)
        if company is None and not financials:
            return None
        periods: dict[str, dict[str, dict[str, Any]]] = {}
        for row in financials:
            basis = "quarterly" if row.period_type.startswith("quarter") else "annual"
            periods.setdefault(f"{basis}_{row.statement}", {})[row.period_end.isoformat()] = dict(row.line_items or {})
        derived: dict[str, Any] = {}
        for output_name, aliases in SERIES.items():
            series: dict[str, float | None] = {}
            for row in sorted(financials, key=lambda item: item.period_end, reverse=True):
                if row.period_type.startswith("quarter"):
                    continue
                candidate = _value(dict(row.line_items or {}), aliases)
                if candidate is not None:
                    series.setdefault(row.period_end.isoformat(), candidate * float(row.scale or 1.0))
            derived[output_name] = series
            derived["latest_" + output_name.removeprefix("annual_")] = next(iter(series.values()), None)
        if company is not None:
            derived.update({
                "market_cap": company.market_cap,
                "pe_ratio_fallback": company.pe_ratio,
                "pb_ratio_fallback": company.pb_ratio,
                "roe_fallback": company.roe,
                "debt_to_equity_fallback": company.debt_to_equity,
                "dividend_yield": company.dividend_yield,
            })
        core_names = (
            "latest_revenue", "latest_operating_income", "latest_net_income", "latest_ebitda",
            "latest_free_cash_flow", "latest_operating_cash_flow", "latest_total_debt", "latest_cash",
            "latest_equity", "latest_current_assets", "latest_current_liabilities", "latest_total_assets",
        )
        # Match the field names used by the current feature builder.
        derived["latest_cash"] = derived.pop("latest_cash_and_equivalents", None)
        fiscal_end = max((row.period_end for row in financials), default=known_by.date())
        missing = [name for name in core_names if derived.get(name) is None]
        revenue_points = len(derived.get("annual_revenue", {}))
        reasons: list[str] = []
        if revenue_points < 3: reasons.append("Fewer than 3 annual revenue points are available.")
        if derived.get("latest_equity") in (None, 0): reasons.append("Missing or non-positive equity blocks ROE-style analysis.")
        quality = max(0.0, 100.0 * (1 - len(missing) / len(core_names)))
        if len(missing) / len(core_names) > 0.35: reasons.append("More than 35% of core fields are missing.")
        profile = company.profile if company is not None else {}
        sector = str(profile.get("mgSector") or profile.get("sector") or "UNKNOWN")
        industry = str(profile.get("mgIndustry") or profile.get("industry") or "UNKNOWN")
        age = max(0, (known_by.date() - fiscal_end).days)
        return FundamentalSnapshot(
            ticker=ticker.strip().upper(), market="INDIA", currency=company.currency if company else "INR",
            sector=sector, industry=industry, as_of_date=known_by.date().isoformat(),
            fiscal_period_end=fiscal_end.isoformat(), raw_statements=periods,
            derived_metrics=derived, missing_fields=missing,
            eligibility_status="ELIGIBLE" if not reasons else "INCOMPLETE", eligibility_reasons=reasons,
            source_freshness={
                "provider": "indianapi_store", "annual_statement_age_days": age,
                "company_observed_at": company.observed_at.isoformat() if company else None,
                "available_at": max((row.available_at for row in financials), default=company.available_at if company else known_by).isoformat(),
            },
            source_version="indianapi_store_v1", data_quality_score=quality,
            effective_statement_age_days=age, effective_period_end=fiscal_end.isoformat(),
            field_provenance={name: {"source": "indianapi_store", "period_end": fiscal_end.isoformat()} for name in derived},
        )

    def snapshots(self, tickers: list[str], *, known_by: datetime) -> list[FundamentalSnapshot]:
        return [item for ticker in tickers if (item := self.snapshot(ticker, known_by=known_by)) is not None]


__all__ = ["IndiaFundamentalAdapter"]
