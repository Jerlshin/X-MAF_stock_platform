"""Financial Modeling Prep Stable API fallback for live market data.

The primary live provider remains yfinance.  This module deliberately exposes a
yfinance-shaped adapter so the existing statement normalization, interim TTM
overlay, factor derivation, and quality gates are reused instead of creating a
second scoring implementation.
"""

from __future__ import annotations

import copy
import math
import os
from dataclasses import replace
from datetime import date, datetime
from typing import Any, Iterable, Mapping

import pandas as pd
import requests

from investment_research.config.fundamental import (
    CORE_FIELDS,
    MAX_CORE_MISSING_RATIO,
    MIN_ANNUAL_REVENUE_POINTS,
)
from investment_research.data.fundamental.factor_definitions import derive_statement_factors
from investment_research.data.fundamental.schemas import FundamentalSnapshot


FMP_STABLE_BASE_URL = "https://financialmodelingprep.com/stable"
FMP_API_KEY_ENV_VARS = ("FMP_API_KEY", "FINANCIAL_MODELING_PREP_API_KEY")
FMP_MATERIAL_METRICS = (
    "annual_revenue",
    "annual_operating_income",
    "annual_net_income",
    "annual_ebitda",
    "annual_gross_profit",
    "annual_pretax_income",
    "annual_tax_provision",
    "annual_free_cash_flow",
    "annual_operating_cash_flow",
    "annual_total_debt",
    "annual_cash",
    "annual_equity",
    "annual_current_assets",
    "annual_current_liabilities",
    "annual_total_assets",
    "annual_total_liabilities",
    "annual_retained_earnings",
    "annual_shares_outstanding",
    "annual_capex",
    "annual_dividends_paid",
    "annual_stock_repurchases",
    "annual_stock_issuance",
    "annual_acquisitions",
    "market_cap",
    "shares_outstanding",
    "pe_ratio_fallback",
    "pb_ratio_fallback",
)


class FMPError(RuntimeError):
    """Base class for sanitized FMP failures."""


class FMPUnavailableError(FMPError):
    """Raised when the provider cannot supply a usable record."""


class FMPResponseError(FMPError):
    """Raised for an HTTP or provider response error without exposing the key."""


def resolve_fmp_api_key(explicit: str | None = None) -> str | None:
    """Resolve the key from process state only.

    Project entrypoints already load their configured environment.  Keeping
    provider code file-agnostic makes unit tests deterministic and prevents
    credential files from being read by a low-level connector.
    """

    if explicit and explicit.strip():
        return explicit.strip()
    for name in FMP_API_KEY_ENV_VARS:
        value = os.getenv(name)
        if value and value.strip():
            return value.strip()
    return None


def fmp_symbol_candidates(ticker: str, market: str | None = None) -> list[str]:
    """Return conservative FMP symbol candidates, primary exchange first."""

    original = str(ticker or "").strip().upper()
    if not original:
        return []
    normalized_market = str(market or "").strip().upper()
    india = normalized_market in {"IN", "INDIA", "NSE", "BSE"} or original.endswith(
        (".NS", ".NSE", ".BO", ".BSE")
    )
    if not india:
        return [original]

    root = original
    for suffix in (".NSE", ".BSE", ".NS", ".BO"):
        if root.endswith(suffix):
            root = root[: -len(suffix)]
            break
    candidates = [original, f"{root}.NS", f"{root}.NSE", f"{root}.BO", f"{root}.BSE"]
    return list(dict.fromkeys(candidate for candidate in candidates if candidate))


def _safe_number(value: Any) -> float | None:
    if value in (None, "", "-", "None", "nan", "NaN"):
        return None
    try:
        parsed = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _first_number(record: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        value = _safe_number(record.get(key))
        if value is not None:
            return value
    return None


def _first_text(record: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = str(record.get(key) or "").strip()
        if value:
            return value
    return ""


def _statement_frame(
    rows: Iterable[Mapping[str, Any]],
    field_map: Mapping[str, tuple[str, ...]],
) -> pd.DataFrame:
    """Build a yfinance-oriented statement frame from FMP records."""

    columns: dict[pd.Timestamp, dict[str, float | None]] = {}
    for row in rows:
        period_text = _first_text(row, "date", "calendarYear", "fiscalYear")
        period = pd.to_datetime(period_text, errors="coerce")
        if pd.isna(period):
            continue
        values = {
            canonical: _first_number(row, *aliases)
            for canonical, aliases in field_map.items()
        }
        columns[pd.Timestamp(period).normalize()] = values
    if not columns:
        return pd.DataFrame()
    return pd.DataFrame(columns).sort_index(axis=1, ascending=False)


INCOME_FIELD_MAP = {
    "Total Revenue": ("revenue",),
    "Operating Income": ("operatingIncome",),
    "Net Income": ("netIncome",),
    "EBITDA": ("ebitda",),
    "Gross Profit": ("grossProfit",),
    "Pretax Income": ("incomeBeforeTax",),
    "Tax Provision": ("incomeTaxExpense",),
}

BALANCE_FIELD_MAP = {
    "Total Debt": ("totalDebt",),
    "Cash And Cash Equivalents": (
        "cashAndCashEquivalents",
        "cashAndShortTermInvestments",
        "cashAndCashEquivalentsAtCarryingValue",
    ),
    "Stockholders Equity": (
        "totalStockholdersEquity",
        "totalEquity",
        "stockholdersEquity",
    ),
    "Current Assets": ("totalCurrentAssets",),
    "Current Liabilities": ("totalCurrentLiabilities",),
    "Total Assets": ("totalAssets",),
    "Total Liabilities Net Minority Interest": (
        "totalLiabilities",
        "totalLiabilitiesAndStockholdersEquity",
    ),
    "Retained Earnings": ("retainedEarnings",),
    "Ordinary Shares Number": (
        "commonStockSharesOutstanding",
        "weightedAverageShsOut",
    ),
}

CASH_FIELD_MAP = {
    "Free Cash Flow": ("freeCashFlow",),
    "Operating Cash Flow": (
        "operatingCashFlow",
        "netCashProvidedByOperatingActivities",
    ),
    "Capital Expenditure": ("capitalExpenditure", "investmentsInPropertyPlantAndEquipment"),
    "Cash Dividends Paid": ("dividendsPaid", "commonDividendsPaid"),
    "Repurchase Of Capital Stock": ("commonStockRepurchased", "stockRepurchased"),
    "Issuance Of Capital Stock": ("commonStockIssued", "stockIssued"),
    "Acquisitions Net": ("acquisitionsNet", "acquisitions"),
}


class FMPStableClient:
    """Small Stable API client with sanitized errors and per-run response cache."""

    def __init__(
        self,
        api_key: str,
        *,
        session: requests.Session | None = None,
        timeout: tuple[float, float] = (5.0, 25.0),
        base_url: str = FMP_STABLE_BASE_URL,
    ) -> None:
        if not str(api_key or "").strip():
            raise ValueError("FMP API key must not be empty")
        self._api_key = str(api_key).strip()
        self.session = session or requests.Session()
        self.timeout = timeout
        self.base_url = base_url.rstrip("/")
        self._cache: dict[tuple[str, tuple[tuple[str, str], ...]], Any] = {}

    @classmethod
    def from_environment(
        cls,
        *,
        session: requests.Session | None = None,
    ) -> "FMPStableClient | None":
        key = resolve_fmp_api_key()
        return cls(key, session=session) if key else None

    def _sanitize(self, value: Any) -> str:
        return str(value or "").replace(self._api_key, "[redacted]")

    def get(self, endpoint: str, **params: Any) -> Any:
        cleaned_endpoint = endpoint.strip("/")
        normalized_params = tuple(
            sorted((str(key), str(value)) for key, value in params.items() if value is not None)
        )
        cache_key = (cleaned_endpoint, normalized_params)
        if cache_key in self._cache:
            return copy.deepcopy(self._cache[cache_key])

        try:
            response = self.session.get(
                f"{self.base_url}/{cleaned_endpoint}",
                params=dict(params),
                timeout=self.timeout,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "StockStartAI/1.0",
                    "apikey": self._api_key,
                },
            )
        except requests.RequestException as exc:
            raise FMPResponseError(
                f"FMP {cleaned_endpoint} request failed: {self._sanitize(exc)}"
            ) from exc
        if not 200 <= int(response.status_code) < 300:
            raise FMPResponseError(
                f"FMP {cleaned_endpoint} returned HTTP {response.status_code}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise FMPResponseError(f"FMP {cleaned_endpoint} returned invalid JSON") from exc

        if isinstance(payload, dict):
            error_text = _first_text(
                payload,
                "Error Message",
                "error",
                "message",
                "Information",
            )
            if error_text:
                raise FMPResponseError(
                    f"FMP {cleaned_endpoint} rejected the request: {self._sanitize(error_text)}"
                )
        self._cache[cache_key] = copy.deepcopy(payload)
        return payload

    @staticmethod
    def _records(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [dict(row) for row in payload if isinstance(row, Mapping)]
        if isinstance(payload, Mapping):
            for key in ("historical", "data", "results"):
                rows = payload.get(key)
                if isinstance(rows, list):
                    return [dict(row) for row in rows if isinstance(row, Mapping)]
        return []

    def profile(self, symbol: str) -> list[dict[str, Any]]:
        return self._records(self.get("profile", symbol=symbol))

    def quote(self, symbol: str) -> list[dict[str, Any]]:
        return self._records(self.get("quote", symbol=symbol))

    def statements(
        self,
        statement: str,
        symbol: str,
        *,
        period: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        if statement not in {"income-statement", "balance-sheet-statement", "cash-flow-statement"}:
            raise ValueError(f"Unsupported FMP statement: {statement}")
        if period not in {"annual", "quarter"}:
            raise ValueError("FMP period must be annual or quarter")
        return self._records(
            self.get(statement, symbol=symbol, period=period, limit=int(limit))
        )

    def resolve_symbol(self, ticker: str, market: str | None = None) -> str:
        candidates = fmp_symbol_candidates(ticker, market)
        for candidate in candidates:
            if self.profile(candidate):
                return candidate

        root = candidates[0].split(".", 1)[0] if candidates else str(ticker).upper()
        search_rows = self._records(self.get("search-symbol", query=root, limit=50))
        candidate_set = set(candidates)
        for row in search_rows:
            symbol = _first_text(row, "symbol").upper()
            exchange = _first_text(
                row,
                "exchangeShortName",
                "exchange",
                "stockExchange",
            ).upper()
            country = _first_text(row, "country").upper()
            if symbol in candidate_set:
                return symbol
            if (
                symbol.split(".", 1)[0] == root
                and any(marker in exchange for marker in ("NSE", "BSE", "INDIA"))
            ) or (symbol.split(".", 1)[0] == root and country == "IN"):
                return symbol
        raise FMPUnavailableError(f"FMP has no supported symbol for {ticker}")

    def price_history_frame(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        """Fetch and normalize Stable full EOD history for one symbol."""

        payload = self.get(
            "historical-price-eod/full",
            symbol=symbol,
            **{"from": start, "to": end},
        )
        rows = self._records(payload)
        if not rows:
            try:
                resolved = self.resolve_symbol(
                    symbol,
                    "INDIA" if symbol.upper().endswith((".NS", ".BO", ".NSE", ".BSE")) else None,
                )
            except FMPError:
                return pd.DataFrame()
            if resolved != symbol:
                rows = self._records(
                    self.get(
                        "historical-price-eod/full",
                        symbol=resolved,
                        **{"from": start, "to": end},
                    )
                )
        normalized_rows: list[dict[str, Any]] = []
        for row in rows:
            parsed_date = pd.to_datetime(row.get("date"), errors="coerce")
            if pd.isna(parsed_date):
                continue
            normalized_rows.append(
                {
                    "Date": pd.Timestamp(parsed_date).normalize(),
                    "Open": _first_number(row, "open"),
                    "High": _first_number(row, "high"),
                    "Low": _first_number(row, "low"),
                    "Close": _first_number(row, "close"),
                    "Adj Close": _first_number(row, "adjClose", "adjustedClose", "close"),
                    "Volume": _first_number(row, "volume"),
                }
            )
        if not normalized_rows:
            return pd.DataFrame()
        frame = pd.DataFrame(normalized_rows).set_index("Date").sort_index()
        start_ts = pd.Timestamp(start).normalize()
        end_ts = pd.Timestamp(end).normalize()
        return frame[(frame.index >= start_ts) & (frame.index < end_ts)].dropna(how="all")


class FMPYFinanceTickerAdapter:
    """Expose FMP profile/statements using attributes consumed by the fetcher."""

    _source_version = "fmp_stable"

    def __init__(self, client: FMPStableClient, ticker: str, market: str) -> None:
        self.requested_ticker = ticker
        self.resolved_symbol = client.resolve_symbol(ticker, market)
        profiles = client.profile(self.resolved_symbol)
        if not profiles:
            raise FMPUnavailableError(f"FMP profile is unavailable for {ticker}")
        profile = profiles[0]
        try:
            quotes = client.quote(self.resolved_symbol)
        except FMPError:
            quotes = []
        quote = quotes[0] if quotes else {}

        def statements(name: str, period: str, limit: int) -> list[dict[str, Any]]:
            try:
                return client.statements(
                    name,
                    self.resolved_symbol,
                    period=period,
                    limit=limit,
                )
            except FMPError:
                return []

        annual_income = statements("income-statement", "annual", 8)
        annual_balance = statements("balance-sheet-statement", "annual", 8)
        annual_cash = statements("cash-flow-statement", "annual", 8)
        quarterly_income = statements("income-statement", "quarter", 12)
        quarterly_balance = statements("balance-sheet-statement", "quarter", 12)
        quarterly_cash = statements("cash-flow-statement", "quarter", 12)
        if not any((annual_income, annual_balance, annual_cash)):
            raise FMPUnavailableError(f"FMP financial statements are unavailable for {ticker}")

        self.info = {
            "currency": _first_text(profile, "currency")
            or _first_text(quote, "currency"),
            "sector": _first_text(profile, "sector"),
            "industry": _first_text(profile, "industry"),
            "marketCap": _first_number(quote, "marketCap")
            or _first_number(profile, "marketCap", "mktCap"),
            "sharesOutstanding": _first_number(quote, "sharesOutstanding")
            or _first_number(profile, "sharesOutstanding"),
            "trailingPE": _first_number(quote, "pe", "priceEarningsRatio"),
            "priceToBook": _first_number(quote, "priceToBookRatio", "priceToBook"),
            "_fmpResolvedSymbol": self.resolved_symbol,
        }
        self.financials = _statement_frame(annual_income, INCOME_FIELD_MAP)
        self.balance_sheet = _statement_frame(annual_balance, BALANCE_FIELD_MAP)
        self.cashflow = _statement_frame(annual_cash, CASH_FIELD_MAP)
        self.quarterly_financials = _statement_frame(quarterly_income, INCOME_FIELD_MAP)
        self.quarterly_balance_sheet = _statement_frame(
            quarterly_balance,
            BALANCE_FIELD_MAP,
        )
        self.quarterly_cashflow = _statement_frame(quarterly_cash, CASH_FIELD_MAP)


class FMPYFinanceClientAdapter:
    """Factory matching the minimal ``Ticker`` contract used by ingestion."""

    source_version = "fmp_stable"

    def __init__(self, client: FMPStableClient, market: str) -> None:
        self.client = client
        self.market = market

    def Ticker(self, symbol: str) -> FMPYFinanceTickerAdapter:  # noqa: N802 - external API shape
        return FMPYFinanceTickerAdapter(self.client, symbol, self.market)


def _usable_series_points(value: Any) -> int:
    if not isinstance(value, Mapping):
        return 0
    return sum(1 for item in value.values() if _safe_number(item) is not None)


def _missing_value(value: Any) -> bool:
    if isinstance(value, Mapping):
        return _usable_series_points(value) == 0
    return _safe_number(value) is None


def _merge_metric(primary: Any, fallback: Any) -> tuple[Any, bool]:
    if isinstance(primary, Mapping) and isinstance(fallback, Mapping):
        merged = dict(primary)
        changed = False
        for period, value in fallback.items():
            if period not in merged or _safe_number(merged.get(period)) is None:
                if _safe_number(value) is not None:
                    merged[period] = value
                    changed = True
        ordered = sorted(
            merged.items(),
            key=lambda item: pd.to_datetime(item[0], errors="coerce")
            if not pd.isna(pd.to_datetime(item[0], errors="coerce"))
            else pd.Timestamp.min,
            reverse=True,
        )
        return dict(ordered), changed
    if _missing_value(primary) and not _missing_value(fallback):
        return copy.deepcopy(fallback), True
    return primary, False


def merge_fundamental_snapshots(
    primary: FundamentalSnapshot,
    fallback: FundamentalSnapshot,
) -> tuple[FundamentalSnapshot, list[str]]:
    """Fill only missing primary values with an FMP snapshot."""

    metrics = copy.deepcopy(primary.derived_metrics)
    filled: list[str] = []
    for name, fallback_value in fallback.derived_metrics.items():
        if name not in metrics:
            if not _missing_value(fallback_value):
                metrics[name] = copy.deepcopy(fallback_value)
                filled.append(name)
            continue
        metrics[name], changed = _merge_metric(metrics[name], fallback_value)
        if changed:
            filled.append(name)

    if not filled:
        return primary, []

    sector = primary.sector or fallback.sector
    metrics.update(derive_statement_factors(metrics, sector=sector))
    missing_fields = [name for name in CORE_FIELDS if _missing_value(metrics.get(name))]
    reasons: list[str] = []
    if _usable_series_points(metrics.get("annual_revenue")) < MIN_ANNUAL_REVENUE_POINTS:
        reasons.append("Fewer than 3 annual revenue points are available.")
    equity = _safe_number(metrics.get("latest_equity"))
    if equity is None or equity <= 0:
        reasons.append("Missing or non-positive equity blocks ROE-style analysis.")
    if len(missing_fields) / float(len(CORE_FIELDS)) > MAX_CORE_MISSING_RATIO:
        reasons.append("More than 35% of core fields are missing.")

    provenance = copy.deepcopy(primary.field_provenance)
    for name in filled:
        if name in fallback.field_provenance:
            provenance[name] = copy.deepcopy(fallback.field_provenance[name])
    fmp_meta = {
        "provider": "financial_modeling_prep",
        "api_version": "stable",
        "resolved_symbol": fallback.source_freshness.get("provider_symbol", ""),
        "fallback_fields": sorted(set(filled)),
        "fallback_core_fields": sorted(set(filled).intersection(CORE_FIELDS)),
    }
    freshness = copy.deepcopy(primary.source_freshness)
    freshness["fmp_fallback"] = fmp_meta
    freshness["field_provenance"] = provenance
    raw_statements = copy.deepcopy(primary.raw_statements)
    raw_statements["fmp_fallback"] = copy.deepcopy(fallback.raw_statements)

    completeness = 100.0 * (1.0 - len(missing_fields) / float(len(CORE_FIELDS)))
    primary_penalty = max(0.0, 100.0 - float(primary.data_quality_score))
    fallback_penalty = max(0.0, 100.0 - float(fallback.data_quality_score))
    quality = max(
        float(primary.data_quality_score),
        completeness - min(primary_penalty, fallback_penalty),
    )
    return (
        replace(
            primary,
            currency=primary.currency or fallback.currency,
            sector=sector,
            industry=primary.industry or fallback.industry,
            fiscal_period_end=primary.fiscal_period_end or fallback.fiscal_period_end,
            raw_statements=raw_statements,
            derived_metrics=metrics,
            missing_fields=missing_fields,
            eligibility_status="ELIGIBLE" if not reasons else "INCOMPLETE",
            eligibility_reasons=reasons,
            source_freshness=freshness,
            source_version=f"{primary.source_version}+fmp_stable",
            data_quality_score=round(min(100.0, max(0.0, quality)), 2),
            field_provenance=provenance,
        ),
        sorted(set(filled)),
    )


def fmp_fallback_needed(snapshot: FundamentalSnapshot) -> bool:
    """Return whether FMP can materially improve a primary snapshot."""

    if snapshot.missing_fields:
        return True
    for name in FMP_MATERIAL_METRICS:
        value = snapshot.derived_metrics.get(name)
        if name == "annual_revenue":
            if _usable_series_points(value) < MIN_ANNUAL_REVENUE_POINTS:
                return True
        elif _missing_value(value):
            return True
    return False
