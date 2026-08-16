"""Ingestion helpers for yfinance-backed fundamental snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from math import isnan
from pathlib import Path
from typing import Any, Dict, Optional

from investment_research.scoring.dimensions import (
    CORE_FIELDS,
    MAX_CORE_MISSING_RATIO,
    MIN_ANNUAL_REVENUE_POINTS,
)
from investment_research.contracts.market import MARKET_BENCHMARKS
from investment_research.data.fundamental.factor_definitions import derive_statement_factors
from investment_research.data.fundamental.interim_overlay import (
    annual_provenance,
    build_interim_overlay,
)
from investment_research.contracts.fundamentals import FundamentalSnapshot
from investment_research.data.fundamental.store import SnapshotStore
from investment_research.platform.paths import CACHE_ROOT


# Points deducted from the data-quality score when scored values rest on an
# unaudited interim view instead of an audited annual statement. Small by
# design: fresh interim data beats stale annual data, but it is not equivalent.
INTERIM_QUALITY_PENALTY = 4.0


def _iso_today() -> str:
    return date.today().isoformat()


def _parse_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)
    candidates = (text, text[:10], text[:7])
    for candidate in candidates:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m", "%Y/%m"):
            try:
                parsed = datetime.strptime(candidate, fmt)
                return parsed.date()
            except ValueError:
                continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _period_key(value: Any) -> str:
    parsed = _parse_date(value)
    return parsed.isoformat() if parsed else str(value)


def _clean_number(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and isnan(value):
            return None
        return float(value)
    text = str(value).strip()
    if text in {"", "None", "nan", "NaN"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _normalize_statement(frame: Any) -> Dict[str, Dict[str, Optional[float]]]:
    if frame is None:
        return {}
    raw = frame.to_dict() if hasattr(frame, "to_dict") else frame
    if not isinstance(raw, dict):
        return {}
    normalized: Dict[str, Dict[str, Optional[float]]] = {}
    for outer_key, inner in raw.items():
        period = _period_key(outer_key)
        if isinstance(inner, dict):
            normalized[period] = {
                str(field): _clean_number(value)
                for field, value in inner.items()
            }
    return normalized


def _sorted_period_map(period_map: Dict[str, Optional[float]]) -> Dict[str, Optional[float]]:
    ordered = sorted(
        period_map.items(),
        key=lambda item: _parse_date(item[0]) or date.min,
        reverse=True,
    )
    return dict(ordered)


def _extract_series(statement_map: Dict[str, Dict[str, Optional[float]]], candidates: list[str]) -> Dict[str, Optional[float]]:
    extracted: Dict[str, Optional[float]] = {}
    for period, fields in statement_map.items():
        value = None
        for candidate in candidates:
            if candidate in fields and fields[candidate] is not None:
                value = fields[candidate]
                break
        extracted[period] = value
    return _sorted_period_map(extracted)


def _latest_value(period_map: Dict[str, Optional[float]]) -> Optional[float]:
    for value in period_map.values():
        if value is not None:
            return value
    return None


def _missing_ratio(values: Dict[str, Any]) -> float:
    missing = sum(1 for key in CORE_FIELDS if values.get(key) is None)
    return missing / float(len(CORE_FIELDS))


def _statement_age_days(as_of_date: str, fiscal_period_end: str) -> Optional[int]:
    as_of = _parse_date(as_of_date)
    fiscal_end = _parse_date(fiscal_period_end)
    if as_of is None or fiscal_end is None:
        return None
    return (as_of - fiscal_end).days


def _configure_yfinance_tz_cache(yfinance_module: Any) -> None:
    """Use a project-local timezone cache to avoid user cache path issues."""
    if not hasattr(yfinance_module, "set_tz_cache_location"):
        return

    cache_dir = CACHE_ROOT / "py-yfinance"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        yfinance_module.set_tz_cache_location(str(cache_dir))
    except OSError:
        # If the cache directory cannot be prepared, continue without overriding.
        return


@dataclass
class FundamentalIngestionService:
    store: SnapshotStore
    client: Any | None = None
    screener_store: Any | None = None
    enable_screener_fallback: bool = True
    # Days added to a quarter end to estimate when its figures became public.
    # 0 is correct for live runs, because the provider only returns statements
    # it has already received. Historical replay and backtests must set the
    # statutory filing lag (45 days for Indian quarterly results under SEBI
    # LODR Regulation 33) so the reconstruction cannot see unpublished figures.
    reporting_lag_days: int = 0

    def _resolve_client(self) -> Any:
        if self.client is not None:
            return self.client
        import yfinance  # type: ignore

        _configure_yfinance_tz_cache(yfinance)
        return yfinance

    def _resolve_ticker(self, symbol: str) -> Any:
        client = self._resolve_client()
        if hasattr(client, "Ticker"):
            return client.Ticker(symbol)
        if hasattr(client, "get_ticker"):
            return client.get_ticker(symbol)
        raise TypeError("Client must expose Ticker() or get_ticker().")

    def fetch_snapshot(
        self,
        ticker: str,
        market: str,
        as_of_date: Optional[str] = None,
        *,
        persist: bool = True,
    ) -> FundamentalSnapshot:
        resolved_as_of = as_of_date or _iso_today()
        yf_ticker = self._resolve_ticker(ticker)
        source_version = str(getattr(yf_ticker, "_source_version", "yfinance"))
        info = getattr(yf_ticker, "info", {}) or {}

        annual_income = _normalize_statement(getattr(yf_ticker, "financials", None))
        annual_balance = _normalize_statement(getattr(yf_ticker, "balance_sheet", None))
        annual_cash = _normalize_statement(getattr(yf_ticker, "cashflow", None))
        quarterly_income = _normalize_statement(getattr(yf_ticker, "quarterly_financials", None))
        quarterly_balance = _normalize_statement(getattr(yf_ticker, "quarterly_balance_sheet", None))
        quarterly_cash = _normalize_statement(getattr(yf_ticker, "quarterly_cashflow", None))

        annual_revenue = _extract_series(annual_income, ["Total Revenue", "TotalRevenue", "Revenue"])
        annual_operating_income = _extract_series(annual_income, ["Operating Income", "OperatingIncome"])
        annual_net_income = _extract_series(annual_income, ["Net Income", "NetIncome"])
        annual_ebitda = _extract_series(annual_income, ["EBITDA", "Ebitda"])
        annual_gross_profit = _extract_series(annual_income, ["Gross Profit", "GrossProfit"])
        annual_pretax_income = _extract_series(
            annual_income,
            ["Pretax Income", "Income Before Tax", "IncomeBeforeTax", "NetIncomeBeforeTaxes"],
        )
        annual_tax_provision = _extract_series(
            annual_income,
            ["Tax Provision", "Income Tax Expense", "IncomeTaxExpense", "ProvisionforIncomeTaxes"],
        )
        annual_free_cash_flow = _extract_series(annual_cash, ["Free Cash Flow", "FreeCashFlow"])
        annual_operating_cash_flow = _extract_series(
            annual_cash,
            ["Operating Cash Flow", "Total Cash From Operating Activities", "OperatingCashFlow"],
        )
        annual_total_debt = _extract_series(annual_balance, ["Total Debt", "TotalDebt"])
        annual_cash_and_equivalents = _extract_series(
            annual_balance,
            ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments", "Cash"],
        )
        annual_equity = _extract_series(annual_balance, ["Stockholders Equity", "Total Stockholder Equity", "StockholdersEquity"])
        annual_current_assets = _extract_series(annual_balance, ["Current Assets", "Total Current Assets", "CurrentAssets"])
        annual_current_liabilities = _extract_series(
            annual_balance,
            ["Current Liabilities", "Total Current Liabilities", "CurrentLiabilities"],
        )
        annual_total_assets = _extract_series(annual_balance, ["Total Assets", "TotalAssets", "Assets"])
        annual_total_liabilities = _extract_series(
            annual_balance,
            ["Total Liabilities Net Minority Interest", "Total Liabilities", "TotalLiabilities"],
        )
        annual_retained_earnings = _extract_series(
            annual_balance,
            ["Retained Earnings", "RetainedEarnings", "Retained Earnings Accumulated Deficit"],
        )
        annual_shares_outstanding = _extract_series(
            annual_balance,
            ["Ordinary Shares Number", "Share Issued", "Common Stock Shares Outstanding"],
        )
        annual_capex = _extract_series(
            annual_cash,
            ["Capital Expenditure", "CapitalExpenditure", "Purchase Of PPE"],
        )
        annual_dividends_paid = _extract_series(
            annual_cash,
            ["Cash Dividends Paid", "Common Stock Dividend Paid", "Dividends Paid"],
        )
        annual_stock_repurchases = _extract_series(
            annual_cash,
            ["Repurchase Of Capital Stock", "Repurchase Of Stock", "Common Stock Payments"],
        )
        annual_stock_issuance = _extract_series(
            annual_cash,
            ["Issuance Of Capital Stock", "Issuance Of Stock", "Net Common Stock Issuance"],
        )
        annual_acquisitions = _extract_series(
            annual_cash,
            ["Acquisitions Net", "Purchase Of Business", "Business Acquisitions"],
        )

        latest_revenue = _latest_value(annual_revenue)
        latest_operating_income = _latest_value(annual_operating_income)
        latest_net_income = _latest_value(annual_net_income)
        latest_ebitda = _latest_value(annual_ebitda)
        latest_free_cash_flow = _latest_value(annual_free_cash_flow)
        latest_operating_cash_flow = _latest_value(annual_operating_cash_flow)
        latest_total_debt = _latest_value(annual_total_debt)
        latest_cash = _latest_value(annual_cash_and_equivalents)
        latest_equity = _latest_value(annual_equity)
        latest_current_assets = _latest_value(annual_current_assets)
        latest_current_liabilities = _latest_value(annual_current_liabilities)
        latest_total_assets = _latest_value(annual_total_assets)

        market_cap = _clean_number(info.get("marketCap"))
        shares_outstanding = _clean_number(info.get("sharesOutstanding"))
        pe_ratio = _clean_number(info.get("trailingPE"))
        pb_ratio = _clean_number(info.get("priceToBook"))

        annual_period_end = next(iter(annual_revenue.keys()), "")

        # --- Tier 2 of the data ladder: interim (TTM) overlay ------------------
        # The quarterly statements were already fetched above. When the newest
        # annual statement is materially stale, prefer a trailing-twelve-month
        # view built from those quarters rather than scoring ratios off a point
        # value that can be well over a year old. Flows are summed over four
        # quarters, balance-sheet items are taken point-in-time, and every
        # overlaid field carries provenance so the substitution is never silent.
        overlay = build_interim_overlay(
            quarterly_income=quarterly_income,
            quarterly_balance=quarterly_balance,
            quarterly_cash=quarterly_cash,
            annual_period_end=annual_period_end,
            as_of_date=resolved_as_of,
            reporting_lag_days=self.reporting_lag_days,
        )

        annual_latest_values = {
            "latest_revenue": latest_revenue,
            "latest_operating_income": latest_operating_income,
            "latest_net_income": latest_net_income,
            "latest_ebitda": latest_ebitda,
            "latest_free_cash_flow": latest_free_cash_flow,
            "latest_operating_cash_flow": latest_operating_cash_flow,
            "latest_total_debt": latest_total_debt,
            "latest_cash": latest_cash,
            "latest_equity": latest_equity,
            "latest_current_assets": latest_current_assets,
            "latest_current_liabilities": latest_current_liabilities,
            "latest_total_assets": latest_total_assets,
        }
        field_provenance = annual_provenance(
            list(annual_latest_values.keys()),
            period_end=annual_period_end,
            reporting_lag_days=self.reporting_lag_days,
        )
        if overlay.applied:
            # The annual statement is stale: the interim view takes over.
            for name, value in overlay.values.items():
                annual_latest_values[name] = value
                field_provenance[name] = overlay.provenance[name]
            gap_filled = []
        else:
            # The annual statement still leads, but any field it does not supply
            # is better filled from quarterly data than left missing. This does
            # not change the basis and each filled field keeps its own
            # provenance, so the substitution stays visible.
            gap_filled = [
                name
                for name, value in overlay.values.items()
                if annual_latest_values.get(name) is None
            ]
            for name in gap_filled:
                annual_latest_values[name] = overlay.values[name]
                field_provenance[name] = overlay.provenance[name]
            if gap_filled:
                overlay.diagnostics.append(
                    "interim_overlay: gap-filled "
                    + ", ".join(sorted(gap_filled))
                    + " from quarterly data without changing the annual basis"
                )

        if overlay.applied or gap_filled:
            latest_revenue = annual_latest_values["latest_revenue"]
            latest_operating_income = annual_latest_values["latest_operating_income"]
            latest_net_income = annual_latest_values["latest_net_income"]
            latest_ebitda = annual_latest_values["latest_ebitda"]
            latest_free_cash_flow = annual_latest_values["latest_free_cash_flow"]
            latest_operating_cash_flow = annual_latest_values["latest_operating_cash_flow"]
            latest_total_debt = annual_latest_values["latest_total_debt"]
            latest_cash = annual_latest_values["latest_cash"]
            latest_equity = annual_latest_values["latest_equity"]
            latest_current_assets = annual_latest_values["latest_current_assets"]
            latest_current_liabilities = annual_latest_values["latest_current_liabilities"]
            latest_total_assets = annual_latest_values["latest_total_assets"]

        latest_values = {
            "latest_revenue": latest_revenue,
            "latest_operating_income": latest_operating_income,
            "latest_net_income": latest_net_income,
            "latest_free_cash_flow": latest_free_cash_flow,
            "latest_operating_cash_flow": latest_operating_cash_flow,
            "latest_total_debt": latest_total_debt,
            "latest_cash": latest_cash,
            "latest_equity": latest_equity,
            "latest_current_assets": latest_current_assets,
            "latest_current_liabilities": latest_current_liabilities,
            "market_cap": market_cap,
        }
        missing_fields = [key for key, value in latest_values.items() if value is None]
        eligibility_reasons = []
        if sum(1 for value in annual_revenue.values() if value is not None) < MIN_ANNUAL_REVENUE_POINTS:
            eligibility_reasons.append("Fewer than 3 annual revenue points are available.")
        if latest_equity is None or latest_equity <= 0:
            eligibility_reasons.append("Missing or non-positive equity blocks ROE-style analysis.")
        if _missing_ratio(latest_values) > MAX_CORE_MISSING_RATIO:
            eligibility_reasons.append("More than 35% of core fields are missing.")

        fiscal_period_end = annual_period_end
        age_days = _statement_age_days(resolved_as_of, fiscal_period_end)

        # Freshness is judged on the statement actually scored. With an interim
        # overlay in force that is the newest quarter, not the stale annual.
        effective_period_end = overlay.period_end if overlay.applied else fiscal_period_end
        effective_age_days = _statement_age_days(resolved_as_of, effective_period_end)
        if effective_age_days is None:
            effective_age_days = age_days

        completeness_score = max(0.0, 100.0 * (1.0 - _missing_ratio(latest_values)))
        freshness_penalty = 0.0
        if effective_age_days is not None and effective_age_days > 540:
            freshness_penalty = 25.0
        elif effective_age_days is not None and effective_age_days > 365:
            freshness_penalty = 10.0
        if overlay.applied:
            # An unaudited interim view is fresher but not equivalent evidence.
            freshness_penalty += INTERIM_QUALITY_PENALTY
        data_quality_score = round(max(0.0, completeness_score - freshness_penalty), 2)

        serialized_provenance = {
            name: record.to_dict() for name, record in sorted(field_provenance.items())
        }
        if source_version != "yfinance":
            for record in serialized_provenance.values():
                source = str(record.get("source") or "")
                if source.startswith("yfinance:"):
                    record["source"] = f"{source_version}:{source.split(':', 1)[1]}"

        derived_metrics = {
            "annual_revenue": annual_revenue,
            "annual_operating_income": annual_operating_income,
            "annual_net_income": annual_net_income,
            "annual_ebitda": annual_ebitda,
            "annual_gross_profit": annual_gross_profit,
            "annual_pretax_income": annual_pretax_income,
            "annual_tax_provision": annual_tax_provision,
            "annual_free_cash_flow": annual_free_cash_flow,
            "annual_operating_cash_flow": annual_operating_cash_flow,
            "annual_total_debt": annual_total_debt,
            "annual_cash": annual_cash_and_equivalents,
            "annual_equity": annual_equity,
            "annual_current_assets": annual_current_assets,
            "annual_current_liabilities": annual_current_liabilities,
            "annual_total_assets": annual_total_assets,
            "annual_total_liabilities": annual_total_liabilities,
            "annual_retained_earnings": annual_retained_earnings,
            "annual_shares_outstanding": annual_shares_outstanding,
            "annual_capex": annual_capex,
            "annual_dividends_paid": annual_dividends_paid,
            "annual_stock_repurchases": annual_stock_repurchases,
            "annual_stock_issuance": annual_stock_issuance,
            "annual_acquisitions": annual_acquisitions,
            "latest_revenue": latest_revenue,
            "latest_operating_income": latest_operating_income,
            "latest_net_income": latest_net_income,
            "latest_ebitda": latest_ebitda,
            "latest_free_cash_flow": latest_free_cash_flow,
            "latest_operating_cash_flow": latest_operating_cash_flow,
            "latest_total_debt": latest_total_debt,
            "latest_cash": latest_cash,
            "latest_equity": latest_equity,
            "latest_current_assets": latest_current_assets,
            "latest_current_liabilities": latest_current_liabilities,
            "latest_total_assets": latest_total_assets,
            "market_cap": market_cap,
            "shares_outstanding": shares_outstanding,
            "pe_ratio_fallback": pe_ratio,
            "pb_ratio_fallback": pb_ratio,
        }
        derived_metrics.update(
            derive_statement_factors(derived_metrics, sector=str(info.get("sector") or ""))
        )

        snapshot = FundamentalSnapshot(
            ticker=ticker,
            market=market,
            currency=str(info.get("currency") or ""),
            sector=str(info.get("sector") or ""),
            industry=str(info.get("industry") or ""),
            as_of_date=resolved_as_of,
            fiscal_period_end=fiscal_period_end,
            raw_statements={
                "annual_income_statement": annual_income,
                "annual_balance_sheet": annual_balance,
                "annual_cash_flow": annual_cash,
                "quarterly_income_statement": quarterly_income,
                "quarterly_balance_sheet": quarterly_balance,
                "quarterly_cash_flow": quarterly_cash,
            },
            derived_metrics=derived_metrics,
            missing_fields=missing_fields,
            eligibility_status="ELIGIBLE" if not eligibility_reasons else "INCOMPLETE",
            eligibility_reasons=eligibility_reasons,
            # The overlay fields also live inside source_freshness because that
            # blob is already persisted as JSON by SnapshotStore, so a snapshot
            # round-trips without a schema migration and older rows without
            # these keys simply fall back to the annual defaults.
            source_freshness={
                "annual_statement_age_days": age_days,
                "latest_statement_period": fiscal_period_end,
                "effective_statement_age_days": effective_age_days,
                "effective_period_end": effective_period_end,
                "statement_basis": overlay.basis,
                "interim_overlay": overlay.to_dict(),
                "field_provenance": serialized_provenance,
                "provider_symbol": str(info.get("_fmpResolvedSymbol") or ticker),
            },
            source_version=source_version,
            data_quality_score=data_quality_score,
            statement_basis=overlay.basis,
            effective_statement_age_days=effective_age_days,
            effective_period_end=effective_period_end,
            field_provenance=serialized_provenance,
        )
        normalized_market = str(market or "").strip().upper()
        if self.enable_screener_fallback and normalized_market in {"IN", "INDIA", "NSE", "BSE"}:
            fallback_store = self.screener_store
            if fallback_store is None:
                from investment_research.data.screener_import.store import (
                    DEFAULT_SCREENER_IMPORT_DB_PATH,
                    ScreenerImportStore,
                )

                if DEFAULT_SCREENER_IMPORT_DB_PATH.exists():
                    fallback_store = ScreenerImportStore(DEFAULT_SCREENER_IMPORT_DB_PATH)
            if fallback_store is not None:
                from investment_research.data.screener_import.store import merge_snapshot_with_import

                snapshot, _ = merge_snapshot_with_import(
                    snapshot,
                    fallback_store,
                    known_by=resolved_as_of,
                )
        if persist:
            self.store.save_snapshot(snapshot)
        return snapshot

    def ingest_benchmark(self, market: str, as_of_date: Optional[str] = None) -> Optional[float]:
        symbol = MARKET_BENCHMARKS[market]
        resolved_as_of = as_of_date or _iso_today()
        yf_ticker = self._resolve_ticker(symbol)
        history = None
        if hasattr(yf_ticker, "history"):
            history = yf_ticker.history(period="5d")
        close = None
        if isinstance(history, dict):
            close_values = history.get("Close") or []
            close = close_values[-1] if close_values else None
        elif hasattr(history, "to_dict"):
            serialized = history.to_dict()
            if isinstance(serialized, dict):
                close_column = serialized.get("Close") or {}
                if isinstance(close_column, dict) and close_column:
                    _, close = sorted(close_column.items())[-1]
        self.store.save_benchmark(market=market, symbol=symbol, as_of_date=resolved_as_of, close=_clean_number(close))
        return _clean_number(close)
