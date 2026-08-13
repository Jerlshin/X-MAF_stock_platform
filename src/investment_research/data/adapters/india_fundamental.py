"""Normalized India company rows to the existing FundamentalSnapshot contract."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable

from investment_research.data.fundamental.india_sectors import (
    UNCLASSIFIED_SECTOR,
    resolve_india_sector,
)
from investment_research.data.fundamental.interim_overlay import (
    BASIS_ANNUAL,
    SOURCE_ANNUAL,
    annual_provenance,
    build_interim_overlay,
    statement_age_days,
)
from investment_research.data.fundamental.schemas import FundamentalSnapshot
from investment_research.data.store.repositories.company import CompanyRepository
from investment_research.data.store.repositories.symbols import SymbolRepository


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


def _scaled_items(items: dict[str, Any], scale: float) -> dict[str, Any]:
    scaled: dict[str, Any] = {}
    for key, value in items.items():
        try:
            scaled[key] = float(value) * scale if value is not None else None
        except (TypeError, ValueError):
            scaled[key] = value
    return scaled


SERIES = {
    "annual_revenue": ("TotalRevenue", "Revenue", "InterestIncomeBank", "NetSales"),
    "annual_operating_income": ("OperatingIncome", "NetInterestIncome", "OperatingProfit"),
    "annual_net_income": ("NetIncome", "NetIncomeAfterTaxes", "ProfitAfterTax"),
    "annual_ebitda": ("EBITDA", "Ebitda"),
    "annual_gross_profit": ("GrossProfit",),
    "annual_pretax_income": ("NetIncomeBeforeTaxes", "IncomeBeforeTax", "PretaxIncome"),
    "annual_tax_provision": ("ProvisionforIncomeTaxes", "IncomeTaxExpense", "TaxProvision"),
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
    "annual_acquisitions": ("AcquisitionsNet", "PurchaseOfBusiness", "BusinessAcquisitions"),
}


def _is_annual_period(value: object) -> bool:
    return str(value or "").strip().lower() in {"annual", "year", "yearly", "fy"}


def _derive_annual_free_cash_flow(derived: dict[str, Any]) -> list[str]:
    """Fill missing annual FCF points from OCF less absolute capex.

    IndianAPI's normalized company history often exposes operating cash flow
    and capital expenditure without a separate FreeCashFlow line.  Keeping the
    transformation here makes the annual-series contract complete without
    confusing interim rows with audited fiscal years.
    """

    free_cash_flow = dict(derived.get("annual_free_cash_flow") or {})
    operating_cash_flow = derived.get("annual_operating_cash_flow") or {}
    capex = derived.get("annual_capex") or {}
    derived_periods: list[str] = []
    for period in sorted(set(operating_cash_flow) & set(capex), reverse=True):
        if free_cash_flow.get(period) is not None:
            continue
        operating_value = operating_cash_flow.get(period)
        capex_value = capex.get(period)
        if operating_value is None or capex_value is None:
            continue
        free_cash_flow[period] = float(operating_value) - abs(float(capex_value))
        derived_periods.append(period)
    derived["annual_free_cash_flow"] = free_cash_flow
    derived["latest_free_cash_flow"] = next(iter(free_cash_flow.values()), None)
    return derived_periods


class IndiaFundamentalAdapter:
    def __init__(
        self,
        repository: CompanyRepository | None = None,
        *,
        symbol_repository: SymbolRepository | None = None,
        allow_current_symbol_metadata: bool = False,
    ) -> None:
        self.repository = repository or CompanyRepository()
        self.symbol_repository = symbol_repository or SymbolRepository(self.repository.engine)
        self.allow_current_symbol_metadata = bool(allow_current_symbol_metadata)

    def snapshot(self, ticker: str, *, known_by: datetime) -> FundamentalSnapshot | None:
        company = self.repository.latest_snapshot(ticker, known_by=known_by)
        financials = self.repository.financials(ticker, known_by=known_by)
        if company is None and not financials:
            return None
        periods: dict[str, dict[str, dict[str, Any]]] = {}
        for row in financials:
            basis = "annual" if _is_annual_period(row.period_type) else "quarterly"
            periods.setdefault(f"{basis}_{row.statement}", {})[
                row.period_end.isoformat()
            ] = _scaled_items(dict(row.line_items or {}), float(row.scale or 1.0))
        derived: dict[str, Any] = {}
        for output_name, aliases in SERIES.items():
            series: dict[str, float | None] = {}
            for row in sorted(financials, key=lambda item: item.period_end, reverse=True):
                if not _is_annual_period(row.period_type):
                    continue
                candidate = _value(dict(row.line_items or {}), aliases)
                if candidate is not None:
                    series.setdefault(row.period_end.isoformat(), candidate * float(row.scale or 1.0))
            derived[output_name] = series
            derived["latest_" + output_name.removeprefix("annual_")] = next(iter(series.values()), None)
        derived_fcf_periods = _derive_annual_free_cash_flow(derived)
        # Preserve both contract spellings.  The scoring path reads
        # ``latest_cash`` while capital-return analysis accepts either annual
        # spelling.
        derived["annual_cash"] = dict(derived.get("annual_cash_and_equivalents") or {})
        derived["latest_cash"] = derived.get("latest_cash_and_equivalents")
        if company is not None:
            derived.update({
                "market_cap": company.market_cap,
                "pe_ratio_fallback": company.pe_ratio,
                "pb_ratio_fallback": company.pb_ratio,
                "roe_fallback": company.roe,
                "debt_to_equity_fallback": company.debt_to_equity,
                "dividend_yield": company.dividend_yield,
            })
        annual_rows = [row for row in financials if _is_annual_period(row.period_type)]
        annual_end = max((row.period_end for row in annual_rows), default=None)
        annual_period_end = annual_end.isoformat() if annual_end is not None else ""
        annual_latest_values = {
            name: derived.get(name)
            for name in (
                "latest_revenue",
                "latest_operating_income",
                "latest_net_income",
                "latest_ebitda",
                "latest_free_cash_flow",
                "latest_operating_cash_flow",
                "latest_total_debt",
                "latest_cash",
                "latest_equity",
                "latest_current_assets",
                "latest_current_liabilities",
                "latest_total_assets",
            )
        }
        field_provenance = {
            name: record.to_dict()
            for name, record in annual_provenance(
                list(annual_latest_values),
                period_end=annual_period_end,
                source="indianapi_store:annual",
            ).items()
        }
        latest_fcf_period = next(iter(derived.get("annual_free_cash_flow", {})), "")
        if latest_fcf_period in derived_fcf_periods:
            field_provenance["latest_free_cash_flow"] = {
                "field": "latest_free_cash_flow",
                "source": "derived:annual_operating_cash_flow_less_abs_capex",
                "period_end": latest_fcf_period,
                "known_by_date": known_by.date().isoformat(),
                "tier": 1,
                "basis": BASIS_ANNUAL,
                "periods_used": 1,
            }
        overlay = build_interim_overlay(
            quarterly_income=periods.get("quarterly_income", {}),
            quarterly_balance=periods.get("quarterly_balance", {}),
            quarterly_cash=periods.get("quarterly_cash", {}),
            annual_period_end=annual_period_end,
            as_of_date=known_by.date().isoformat(),
            # Repository reads already enforce available_at <= known_by; adding
            # a second assumed lag would discard information that is explicitly
            # known to have arrived before the decision boundary.
            reporting_lag_days=0,
            flow_source="indianapi_store:quarterly_ttm",
            point_source="indianapi_store:quarterly_point",
        )
        gap_filled: list[str] = []
        if overlay.applied:
            for name, value in overlay.values.items():
                annual_latest_values[name] = value
                field_provenance[name] = overlay.provenance[name].to_dict()
        else:
            gap_filled = [
                name
                for name, value in overlay.values.items()
                if annual_latest_values.get(name) is None
            ]
            for name in gap_filled:
                annual_latest_values[name] = overlay.values[name]
                field_provenance[name] = overlay.provenance[name].to_dict()
        derived.update(annual_latest_values)

        core_names = (
            "latest_revenue", "latest_operating_income", "latest_net_income", "latest_ebitda",
            "latest_free_cash_flow", "latest_operating_cash_flow", "latest_total_debt", "latest_cash",
            "latest_equity", "latest_current_assets", "latest_current_liabilities", "latest_total_assets",
        )
        fiscal_end = annual_end or max(
            (row.period_end for row in financials), default=known_by.date()
        )
        missing = [name for name in core_names if derived.get(name) is None]
        revenue_points = len(derived.get("annual_revenue", {}))
        reasons: list[str] = []
        if revenue_points < 3: reasons.append("Fewer than 3 annual revenue points are available.")
        if derived.get("latest_equity") in (None, 0): reasons.append("Missing or non-positive equity blocks ROE-style analysis.")
        quality = max(0.0, 100.0 * (1 - len(missing) / len(core_names)))
        if len(missing) / len(core_names) > 0.35: reasons.append("More than 35% of core fields are missing.")
        profile = dict(company.profile or {}) if company is not None else {}
        symbol = (
            self.symbol_repository.resolve(ticker)
            if self.allow_current_symbol_metadata
            else None
        )
        sector_resolution = resolve_india_sector(
            pit_sectors=(
                *(value for value in (
                    getattr(symbol, "sector", None),
                    profile.get("pitSector"),
                    profile.get("membershipSector"),
                ) if value),
            ),
            provider_sectors=(profile.get("mgSector"), profile.get("sector")),
            industries=(
                getattr(symbol, "industry", None),
                profile.get("mgIndustry"),
                profile.get("industry"),
            ),
        )
        sector = sector_resolution.sector
        industry = str(
            profile.get("mgIndustry")
            or profile.get("industry")
            or getattr(symbol, "industry", None)
            or "Industry not classified"
        )
        annual_age = statement_age_days(known_by.date(), annual_period_end)
        effective_period_end = (
            overlay.period_end if overlay.applied and overlay.period_end else fiscal_end.isoformat()
        )
        effective_age = statement_age_days(known_by.date(), effective_period_end)
        age = max(0, annual_age if annual_age is not None else (known_by.date() - fiscal_end).days)
        effective_age = max(0, effective_age if effective_age is not None else age)
        statement_basis = overlay.basis if overlay.applied else BASIS_ANNUAL
        field_provenance["sector"] = {
            "source": sector_resolution.source,
            "raw_value": sector_resolution.raw_value,
            "available_at": company.available_at.isoformat() if company is not None else None,
        }
        available_at = max(
            (row.available_at for row in financials),
            default=company.available_at if company else known_by,
        )
        return FundamentalSnapshot(
            ticker=ticker.strip().upper(), market="INDIA", currency=company.currency if company else "INR",
            sector=sector, industry=industry, as_of_date=known_by.date().isoformat(),
            fiscal_period_end=fiscal_end.isoformat(), raw_statements=periods,
            derived_metrics=derived, missing_fields=missing,
            eligibility_status="ELIGIBLE" if not reasons else "INCOMPLETE", eligibility_reasons=reasons,
            source_freshness={
                "provider": "indianapi_store", "annual_statement_age_days": age,
                "company_observed_at": company.observed_at.isoformat() if company else None,
                "available_at": available_at.isoformat(),
                "sector_source": sector_resolution.source,
                "sector_classified": sector != UNCLASSIFIED_SECTOR,
                "statement_basis": statement_basis,
                "effective_statement_age_days": effective_age,
                "effective_period_end": effective_period_end,
                "interim_overlay": overlay.to_dict(),
                "interim_gap_filled_fields": sorted(gap_filled),
                "derived_annual_free_cash_flow_periods": sorted(derived_fcf_periods),
            },
            source_version="indianapi_store_v1", data_quality_score=quality,
            statement_basis=statement_basis,
            effective_statement_age_days=effective_age,
            effective_period_end=effective_period_end,
            field_provenance=field_provenance,
        )

    def snapshots(self, tickers: list[str], *, known_by: datetime) -> list[FundamentalSnapshot]:
        return [item for ticker in tickers if (item := self.snapshot(ticker, known_by=known_by)) is not None]


__all__ = ["IndiaFundamentalAdapter"]
