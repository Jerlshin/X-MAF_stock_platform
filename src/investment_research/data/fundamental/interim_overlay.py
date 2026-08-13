"""Interim (TTM) overlay derived from quarterly statements.

Tier 2 of the fundamental data ladder.  When the newest *annual* statement is
stale, the quarterly statements the provider already returns can supply a much
fresher point-in-time view of the same company without adding a provider,
credential, scrape or network call.  The quarterly frames are already fetched
and stored in ``FundamentalSnapshot.raw_statements``; before this module they
were only consumed by the LambdaMART feature builder, so the deterministic
scoring path was reading annual-only values that could be well over a year old.

Design rules this module follows:

* **Never silently substitute.**  Every overlaid value carries a
  :class:`FieldProvenance` record naming its source, period end, assumed
  known-by date and tier.  Downstream confidence scoring reads the basis and
  discounts an unaudited interim view relative to an audited annual one.
* **Flows are summed, stocks are not.**  Income-statement and cash-flow items
  are trailing-twelve-month sums over exactly four quarters.  Balance-sheet
  items are point-in-time and are taken from the newest quarter as-is.
* **No partial TTM.**  A flow field with fewer than four usable quarters is not
  overlaid at all.  Annualising two or three quarters invents a number.
* **No look-ahead.**  A quarter is only usable when its assumed known-by date
  is on or before the decision date.  See ``reporting_lag_days``.
* **Deterministic.**  Period maps are sorted explicitly and no wall-clock time
  is read, so replaying a run manifest reproduces the overlay exactly.

The small date/number helpers below are intentionally local rather than
imported from ``fetcher``: ``fetcher`` imports *this* module, so sharing them
the other way would be circular.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from math import isnan
from typing import Any, Dict, List, Mapping, Optional, Tuple

# Quarters required before a trailing-twelve-month sum is considered complete.
TTM_QUARTERS = 4

# Minimum freshness gain, in days, before the interim view displaces the annual
# one.  Without this an annual statement filed days before a quarter end would
# flip basis on every run for no informational benefit.
MIN_FRESHNESS_GAIN_DAYS = 45

# An audited annual statement younger than this keeps the basis even when
# newer quarters exist.  Audited figures are stronger evidence, so they are only
# displaced once they stop being current.  This matches the full-credit window
# of the statement-freshness confidence component, so a company with a recent
# annual filing is never pushed onto a weaker basis for no freshness gain.
MAX_FRESH_ANNUAL_AGE_DAYS = 120

# Multiplier applied to the statement-freshness confidence component when the
# effective view is unaudited interim data rather than an audited annual
# statement.  Fresher, but not equivalent evidence.
INTERIM_BASIS_CONFIDENCE_FACTOR = 0.90

BASIS_ANNUAL = "audited_annual"
BASIS_INTERIM = "unaudited_interim_ttm"
BASIS_OPERATOR_IMPORT = "operator_imported_annual"

# The provenance vocabulary for the whole fundamental data ladder. Every scored
# value names one of these, so no substitution anywhere in the ladder is silent.
SOURCE_ANNUAL = "yfinance:annual"
SOURCE_TTM = "yfinance:quarterly_ttm"
SOURCE_POINT = "yfinance:quarterly_point"
SOURCE_OPERATOR_IMPORT = "screener_import:annual"

TIER_ANNUAL = 1           # primary provider, audited annual statements
TIER_INTERIM = 2          # same provider, unaudited quarterly / TTM
TIER_OPERATOR_IMPORT = 3  # authorized operator-supplied file (Screener export)

# Flow fields: summed across the trailing four quarters.
FLOW_FIELD_CANDIDATES: Dict[str, Tuple[str, List[str]]] = {
    "latest_revenue": ("income", ["Total Revenue", "TotalRevenue", "Revenue"]),
    "latest_operating_income": ("income", ["Operating Income", "OperatingIncome"]),
    "latest_net_income": ("income", ["Net Income", "NetIncome"]),
    "latest_ebitda": ("income", ["EBITDA", "Ebitda"]),
    "latest_free_cash_flow": ("cash", ["Free Cash Flow", "FreeCashFlow"]),
    "latest_operating_cash_flow": (
        "cash",
        ["Operating Cash Flow", "Total Cash From Operating Activities", "OperatingCashFlow"],
    ),
}

# Stock fields: point-in-time, taken from the newest usable quarter.
STOCK_FIELD_CANDIDATES: Dict[str, Tuple[str, List[str]]] = {
    "latest_total_debt": ("balance", ["Total Debt", "TotalDebt"]),
    "latest_cash": (
        "balance",
        [
            "Cash And Cash Equivalents",
            "Cash Cash Equivalents And Short Term Investments",
            "Cash",
        ],
    ),
    "latest_equity": (
        "balance",
        ["Stockholders Equity", "Total Stockholder Equity", "StockholdersEquity"],
    ),
    "latest_current_assets": (
        "balance",
        ["Current Assets", "Total Current Assets", "CurrentAssets"],
    ),
    "latest_current_liabilities": (
        "balance",
        ["Current Liabilities", "Total Current Liabilities", "CurrentLiabilities"],
    ),
    "latest_total_assets": ("balance", ["Total Assets", "TotalAssets", "Assets"]),
}


@dataclass(frozen=True)
class FieldProvenance:
    """Where a single scored value actually came from."""

    field: str
    source: str
    period_end: str
    known_by_date: str
    tier: int
    basis: str
    periods_used: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "field": self.field,
            "source": self.source,
            "period_end": self.period_end,
            "known_by_date": self.known_by_date,
            "tier": self.tier,
            "basis": self.basis,
            "periods_used": self.periods_used,
        }


@dataclass
class InterimOverlay:
    """Result of attempting to build a fresher interim view."""

    applied: bool = False
    values: Dict[str, float] = field(default_factory=dict)
    provenance: Dict[str, FieldProvenance] = field(default_factory=dict)
    period_end: str = ""
    basis: str = BASIS_ANNUAL
    quarters_available: int = 0
    freshness_gain_days: Optional[int] = None
    diagnostics: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "applied": self.applied,
            "period_end": self.period_end,
            "basis": self.basis,
            "quarters_available": self.quarters_available,
            "freshness_gain_days": self.freshness_gain_days,
            "fields": sorted(self.values.keys()),
            "provenance": {
                name: record.to_dict() for name, record in sorted(self.provenance.items())
            },
            "diagnostics": list(self.diagnostics),
        }


def _parse_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[: len(fmt) + 2].strip(), fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def _clean_number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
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


def _extract_quarterly_series(
    statement: Mapping[str, Mapping[str, Any]] | None,
    candidates: List[str],
) -> List[Tuple[date, float]]:
    """Return ``(period_end, value)`` pairs, newest first, skipping gaps."""

    if not statement:
        return []
    rows: List[Tuple[date, float]] = []
    for period, fields in statement.items():
        parsed_period = _parse_date(period)
        if parsed_period is None or not isinstance(fields, Mapping):
            continue
        value = None
        for candidate in candidates:
            if candidate in fields:
                value = _clean_number(fields[candidate])
                if value is not None:
                    break
        if value is None:
            continue
        rows.append((parsed_period, value))
    rows.sort(key=lambda item: item[0], reverse=True)
    return rows


def _known_by(period_end: date, reporting_lag_days: int) -> date:
    return period_end + timedelta(days=max(0, int(reporting_lag_days)))


def _usable_rows(
    rows: List[Tuple[date, float]],
    decision_date: date,
    reporting_lag_days: int,
) -> List[Tuple[date, float]]:
    return [
        (period_end, value)
        for period_end, value in rows
        if _known_by(period_end, reporting_lag_days) <= decision_date
    ]


def _newest_usable_quarter_end(
    statements: Mapping[str, Mapping[str, Mapping[str, Any]]],
    decision_date: date,
    reporting_lag_days: int,
) -> Tuple[Optional[date], int]:
    """Newest quarter end that was knowable by ``decision_date``, and its depth."""

    period_ends: set[date] = set()
    for statement in statements.values():
        if not statement:
            continue
        for period in statement.keys():
            parsed = _parse_date(period)
            if parsed is not None:
                period_ends.add(parsed)
    usable = sorted(
        (
            period
            for period in period_ends
            if _known_by(period, reporting_lag_days) <= decision_date
        ),
        reverse=True,
    )
    if not usable:
        return None, 0
    return usable[0], len(usable)


def build_interim_overlay(
    *,
    quarterly_income: Mapping[str, Mapping[str, Any]] | None,
    quarterly_balance: Mapping[str, Mapping[str, Any]] | None,
    quarterly_cash: Mapping[str, Mapping[str, Any]] | None,
    annual_period_end: Any,
    as_of_date: Any,
    reporting_lag_days: int = 0,
    min_freshness_gain_days: int = MIN_FRESHNESS_GAIN_DAYS,
    max_fresh_annual_age_days: int = MAX_FRESH_ANNUAL_AGE_DAYS,
    flow_source: str = SOURCE_TTM,
    point_source: str = SOURCE_POINT,
) -> InterimOverlay:
    """Derive a fresher interim view from quarterly statements.

    Parameters
    ----------
    quarterly_income, quarterly_balance, quarterly_cash:
        Normalised ``{period_end: {field: value}}`` maps as produced by the
        fetcher.  Any of them may be empty.
    annual_period_end:
        Fiscal period end of the newest annual statement.  The overlay only
        applies when the quarterly view is materially fresher than this.
    as_of_date:
        The run's decision date.  Nothing knowable only after this date is used.
    reporting_lag_days:
        Days added to a quarter end to estimate when the figures became public.
        ``0`` is correct for **live** runs: the provider only exposes results it
        has already received, so a returned quarter is by definition published.
        **Historical replay and backtests must pass the statutory filing lag**
        (45 days for Indian quarterly results under SEBI LODR Regulation 33),
        otherwise the reconstruction sees figures the market did not have.
    min_freshness_gain_days:
        The interim view must beat the annual period end by at least this many
        days before it is used, which stops the basis oscillating run to run.
    max_fresh_annual_age_days:
        While the annual statement is younger than this it keeps the basis, and
        the overlay is used only to fill fields the annual statement is missing.
        Audited figures are preferred whenever they are still current.

    Returns
    -------
    InterimOverlay
        ``applied=True`` means the interim view takes over as the scoring basis.
        ``applied=False`` with a non-empty ``values`` means the annual basis is
        retained and the returned fields are offered for gap-filling only.
    """

    overlay = InterimOverlay()
    decision_date = _parse_date(as_of_date)
    if decision_date is None:
        overlay.diagnostics.append("interim_overlay: unusable as_of_date; kept annual basis")
        return overlay

    statements = {
        "income": quarterly_income or {},
        "balance": quarterly_balance or {},
        "cash": quarterly_cash or {},
    }
    newest_quarter, quarters_available = _newest_usable_quarter_end(
        statements, decision_date, reporting_lag_days
    )
    overlay.quarters_available = quarters_available
    if newest_quarter is None:
        overlay.diagnostics.append(
            "interim_overlay: no quarterly period was knowable by the decision date; kept annual basis"
        )
        return overlay

    annual_end = _parse_date(annual_period_end)
    # Whether the interim view is allowed to take over as the scoring basis.
    # When it is not, usable quarterly values are still returned so the caller
    # can gap-fill fields the annual statement does not supply.
    takeover_allowed = True
    if annual_end is not None:
        gain = (newest_quarter - annual_end).days
        overlay.freshness_gain_days = gain
        annual_age = (decision_date - annual_end).days
        if gain < min_freshness_gain_days:
            takeover_allowed = False
            overlay.diagnostics.append(
                f"interim_overlay: quarterly view is only {gain}d fresher than the annual "
                f"statement (< {min_freshness_gain_days}d); kept annual basis"
            )
        elif annual_age <= max_fresh_annual_age_days:
            takeover_allowed = False
            overlay.diagnostics.append(
                f"interim_overlay: annual statement is still current ({annual_age}d "
                f"<= {max_fresh_annual_age_days}d); kept audited annual basis, "
                "quarterly values offered for gap-filling only"
            )
    else:
        overlay.freshness_gain_days = None

    known_by = _known_by(newest_quarter, reporting_lag_days).isoformat()
    period_end_iso = newest_quarter.isoformat()

    # --- Flow fields: trailing twelve months, all four quarters or nothing ---
    for name, (statement_key, candidates) in FLOW_FIELD_CANDIDATES.items():
        rows = _usable_rows(
            _extract_quarterly_series(statements[statement_key], candidates),
            decision_date,
            reporting_lag_days,
        )
        if len(rows) < TTM_QUARTERS:
            if rows:
                overlay.diagnostics.append(
                    f"interim_overlay: {name} has {len(rows)} usable quarter(s), "
                    f"needs {TTM_QUARTERS}; left on annual basis"
                )
            continue
        window = rows[:TTM_QUARTERS]
        if window[0][0] != newest_quarter:
            overlay.diagnostics.append(
                f"interim_overlay: {name} newest quarter {window[0][0].isoformat()} "
                f"lags the statement period {period_end_iso}; left on annual basis"
            )
            continue
        overlay.values[name] = float(sum(value for _period, value in window))
        overlay.provenance[name] = FieldProvenance(
            field=name,
            source=flow_source,
            period_end=period_end_iso,
            known_by_date=known_by,
            tier=TIER_INTERIM,
            basis=BASIS_INTERIM,
            periods_used=TTM_QUARTERS,
        )

    # --- Stock fields: newest usable quarter, point-in-time ---
    for name, (statement_key, candidates) in STOCK_FIELD_CANDIDATES.items():
        rows = _usable_rows(
            _extract_quarterly_series(statements[statement_key], candidates),
            decision_date,
            reporting_lag_days,
        )
        if not rows:
            continue
        period_end, value = rows[0]
        overlay.values[name] = float(value)
        overlay.provenance[name] = FieldProvenance(
            field=name,
            source=point_source,
            period_end=period_end.isoformat(),
            known_by_date=_known_by(period_end, reporting_lag_days).isoformat(),
            tier=TIER_INTERIM,
            basis=BASIS_INTERIM,
            periods_used=1,
        )

    if not overlay.values:
        overlay.diagnostics.append(
            "interim_overlay: no field had enough quarterly coverage; kept annual basis"
        )
        return overlay

    if not takeover_allowed:
        # Values stay available for gap-filling, but the basis does not change.
        overlay.period_end = period_end_iso
        return overlay

    overlay.applied = True
    overlay.period_end = period_end_iso
    overlay.basis = BASIS_INTERIM
    overlay.diagnostics.append(
        f"interim_overlay: applied {len(overlay.values)} field(s) on a "
        f"{period_end_iso} interim basis ({overlay.freshness_gain_days}d fresher than annual)"
    )
    return overlay


def annual_provenance(
    fields: List[str],
    *,
    period_end: Any,
    reporting_lag_days: int = 0,
    source: str = SOURCE_ANNUAL,
) -> Dict[str, FieldProvenance]:
    """Provenance records for values left on the annual basis."""

    parsed = _parse_date(period_end)
    period_iso = parsed.isoformat() if parsed else str(period_end or "")
    known_by = (
        _known_by(parsed, reporting_lag_days).isoformat() if parsed else period_iso
    )
    return {
        name: FieldProvenance(
            field=name,
            source=source,
            period_end=period_iso,
            known_by_date=known_by,
            tier=TIER_ANNUAL,
            basis=BASIS_ANNUAL,
            periods_used=1,
        )
        for name in fields
    }


def statement_age_days(as_of_date: Any, period_end: Any) -> Optional[int]:
    as_of = _parse_date(as_of_date)
    parsed = _parse_date(period_end)
    if as_of is None or parsed is None:
        return None
    return (as_of - parsed).days
