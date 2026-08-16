"""Authorized CSV/XLSX import store; no Screener HTML is fetched or scraped."""

from __future__ import annotations

import copy
import csv
import hashlib
import json
import math
import re
import sqlite3
import threading
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from investment_research.scoring.dimensions import (
    CORE_FIELDS,
    MAX_CORE_MISSING_RATIO,
    MIN_ANNUAL_REVENUE_POINTS,
)
from investment_research.data.fundamental.interim_overlay import (
    BASIS_OPERATOR_IMPORT,
    SOURCE_OPERATOR_IMPORT,
    TIER_OPERATOR_IMPORT,
)
from investment_research.contracts.fundamentals import FundamentalSnapshot
from investment_research.analysis.ownership.signals import OwnershipRiskOverlay
from investment_research.platform.paths import CACHE_ROOT


DEFAULT_SCREENER_IMPORT_DB_PATH = CACHE_ROOT / "screener_import.sqlite"

FUNDAMENTAL_REQUIRED = {
    "ticker",
    "period_end",
    "period_type",
    "scope",
    "currency",
    "value_scale",
}
SHAREHOLDING_REQUIRED = {"ticker", "as_of_date"}
AMOUNT_FIELDS = {
    "revenue",
    "operating_income",
    "net_income",
    "ebitda",
    "gross_profit",
    "pretax_income",
    "tax_provision",
    "free_cash_flow",
    "operating_cash_flow",
    "total_debt",
    "cash",
    "equity",
    "current_assets",
    "current_liabilities",
    "total_assets",
    "total_liabilities",
    "retained_earnings",
    "shares_outstanding",
    "capex",
    "dividends_paid",
    "stock_repurchases",
    "stock_issuance",
    "acquisitions",
    "market_cap",
}
RATIO_FIELDS = {"roe", "debt_to_equity"}
SHAREHOLDING_FIELDS = {
    "promoter_pct",
    "promoter_pledged_pct",
    "pledge_pct",
    "fii_pct",
    "dii_pct",
    "mf_pct",
    "public_pct",
}
SCALE_FACTORS = {
    "unit": 1.0,
    "units": 1.0,
    "1": 1.0,
    "thousand": 1_000.0,
    "thousands": 1_000.0,
    "lakh": 100_000.0,
    "lakhs": 100_000.0,
    "million": 1_000_000.0,
    "millions": 1_000_000.0,
    "crore": 10_000_000.0,
    "crores": 10_000_000.0,
    "billion": 1_000_000_000.0,
    "billions": 1_000_000_000.0,
}
SERIES_MAP = {
    "revenue": "annual_revenue",
    "operating_income": "annual_operating_income",
    "net_income": "annual_net_income",
    "ebitda": "annual_ebitda",
    "gross_profit": "annual_gross_profit",
    "pretax_income": "annual_pretax_income",
    "tax_provision": "annual_tax_provision",
    "free_cash_flow": "annual_free_cash_flow",
    "operating_cash_flow": "annual_operating_cash_flow",
    "total_debt": "annual_total_debt",
    "cash": "annual_cash",
    "equity": "annual_equity",
    "current_assets": "annual_current_assets",
    "current_liabilities": "annual_current_liabilities",
    "total_assets": "annual_total_assets",
    "total_liabilities": "annual_total_liabilities",
    "retained_earnings": "annual_retained_earnings",
    "shares_outstanding": "annual_shares_outstanding",
    "capex": "annual_capex",
    "dividends_paid": "annual_dividends_paid",
    "stock_repurchases": "annual_stock_repurchases",
    "stock_issuance": "annual_stock_issuance",
    "acquisitions": "annual_acquisitions",
}
LATEST_MAP = {
    "revenue": "latest_revenue",
    "operating_income": "latest_operating_income",
    "net_income": "latest_net_income",
    "ebitda": "latest_ebitda",
    "free_cash_flow": "latest_free_cash_flow",
    "operating_cash_flow": "latest_operating_cash_flow",
    "total_debt": "latest_total_debt",
    "cash": "latest_cash",
    "equity": "latest_equity",
    "current_assets": "latest_current_assets",
    "current_liabilities": "latest_current_liabilities",
    "total_assets": "latest_total_assets",
}


SCHEMA = """
CREATE TABLE IF NOT EXISTS screener_import_files (
    source_hash TEXT PRIMARY KEY,
    source_filename TEXT NOT NULL,
    imported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS screener_fundamentals (
    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    period_end TEXT NOT NULL,
    period_type TEXT NOT NULL,
    scope TEXT NOT NULL,
    currency TEXT NOT NULL,
    value_scale REAL NOT NULL,
    values_json TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    UNIQUE (ticker, period_end, period_type, scope, source_hash),
    FOREIGN KEY (source_hash) REFERENCES screener_import_files(source_hash)
);
CREATE INDEX IF NOT EXISTS idx_screener_fundamental_pit
    ON screener_fundamentals (ticker, imported_at DESC, period_end DESC);
CREATE TABLE IF NOT EXISTS screener_shareholding (
    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    values_json TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    UNIQUE (ticker, as_of_date, source_hash),
    FOREIGN KEY (source_hash) REFERENCES screener_import_files(source_hash)
);
CREATE INDEX IF NOT EXISTS idx_screener_shareholding_pit
    ON screener_shareholding (ticker, imported_at DESC, as_of_date DESC);
"""


def _utc(value: datetime | None = None) -> datetime:
    resolved = value or datetime.now(timezone.utc)
    if resolved.tzinfo is None:
        resolved = resolved.replace(tzinfo=timezone.utc)
    return resolved.astimezone(timezone.utc)


def _ticker(value: Any) -> str:
    ticker = str(value or "").strip().upper()
    if not ticker:
        raise ValueError("ticker must not be empty")
    if "." not in ticker:
        ticker = f"{ticker}.NS"
    return ticker


def _date(value: Any, field: str) -> str:
    try:
        parsed = datetime.fromisoformat(str(value or "").strip()[:10]).date()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an ISO date") from exc
    return parsed.isoformat()


def _number(value: Any, field: str, *, allow_missing: bool = True) -> float | None:
    if value is None or str(value).strip() in {"", "-", "NA", "N/A", "nan", "None"}:
        if allow_missing:
            return None
        raise ValueError(f"{field} is required")
    text = str(value).strip()
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()").replace(",", "")
    text = re.sub(r"^[₹$€£]", "", text).strip()
    try:
        parsed = float(text)
    except ValueError as exc:
        raise ValueError(f"{field} must be numeric") from exc
    if negative:
        parsed = -parsed
    if not math.isfinite(parsed):
        raise ValueError(f"{field} must be finite")
    return parsed


def _scale(value: Any) -> float:
    text = str(value or "").strip().lower()
    if text in SCALE_FACTORS:
        return SCALE_FACTORS[text]
    parsed = _number(value, "value_scale", allow_missing=False)
    if parsed is None or parsed <= 0:
        raise ValueError("value_scale must be positive")
    return parsed


def _percentage(value: Any, field: str) -> float | None:
    parsed = _number(value, field)
    if parsed is not None and not 0.0 <= parsed <= 100.0:
        raise ValueError(f"{field} must be between 0 and 100")
    return parsed


def _ratio(value: Any, field: str) -> float | None:
    parsed = _number(value, field)
    if parsed is not None and abs(parsed) > 100:
        raise ValueError(f"{field} must be a decimal ratio, not a percentage")
    return parsed


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1_048_576), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _known_by_date(value: str | date | datetime) -> str:
    if isinstance(value, datetime):
        return _utc(value).date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return _date(value, "known_by")


@dataclass(frozen=True)
class ImportedFundamental:
    ticker: str
    period_end: str
    period_type: str
    scope: str
    currency: str
    values: Mapping[str, float | None]
    imported_at: datetime
    source_hash: str


@dataclass(frozen=True)
class ImportedShareholding:
    ticker: str
    as_of_date: str
    values: Mapping[str, float | None]
    imported_at: datetime
    source_hash: str


class ScreenerImportStore:
    """Operator-provided import store with import-time PIT availability."""

    def __init__(self, path: str | Path = DEFAULT_SCREENER_IMPORT_DB_PATH):
        self.path = str(Path(path).expanduser().resolve())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @staticmethod
    def _validate_columns(rows: list[dict[str, Any]], required: set[str], kind: str) -> None:
        if not rows:
            raise ValueError(f"{kind} import contains no rows")
        missing = required - set(rows[0])
        if missing:
            raise ValueError(f"{kind} import missing columns: {', '.join(sorted(missing))}")

    @staticmethod
    def _fundamental_rows(rows: list[dict[str, Any]], imported_at: datetime) -> list[dict[str, Any]]:
        ScreenerImportStore._validate_columns(rows, FUNDAMENTAL_REQUIRED, "fundamentals")
        normalized: list[dict[str, Any]] = []
        seen: dict[tuple[str, str, str, str], str] = {}
        for index, row in enumerate(rows, start=2):
            try:
                ticker = _ticker(row.get("ticker"))
                period_end = _date(row.get("period_end"), "period_end")
                if period_end > imported_at.date().isoformat():
                    raise ValueError("period_end cannot be in the future at import time")
                period_type = str(row.get("period_type") or "").strip().lower()
                if period_type not in {"annual", "quarterly"}:
                    raise ValueError("period_type must be annual or quarterly")
                scope = str(row.get("scope") or "").strip().lower()
                if scope not in {"consolidated", "standalone"}:
                    raise ValueError("scope must be consolidated or standalone")
                currency = str(row.get("currency") or "").strip().upper()
                if not re.fullmatch(r"[A-Z]{3}", currency):
                    raise ValueError("currency must be a three-letter code")
                factor = _scale(row.get("value_scale"))
                values: dict[str, float | None] = {}
                for field in AMOUNT_FIELDS:
                    parsed = _number(row.get(field), field)
                    values[field] = None if parsed is None else parsed * factor
                for field in RATIO_FIELDS:
                    values[field] = _ratio(row.get(field), field)
                if not any(value is not None for value in values.values()):
                    raise ValueError("at least one statement, market-cap, or ratio value is required")
                payload = json.dumps(values, sort_keys=True)
                key = (ticker, period_end, period_type, scope)
                if key in seen and seen[key] != payload:
                    raise ValueError("duplicate row key has conflicting values")
                seen[key] = payload
                if seen[key] == payload and any(
                    item["ticker"] == ticker
                    and item["period_end"] == period_end
                    and item["period_type"] == period_type
                    and item["scope"] == scope
                    for item in normalized
                ):
                    continue
                normalized.append(
                    {
                        "ticker": ticker,
                        "period_end": period_end,
                        "period_type": period_type,
                        "scope": scope,
                        "currency": currency,
                        "value_scale": factor,
                        "values": values,
                    }
                )
            except ValueError as exc:
                raise ValueError(f"fundamentals row {index}: {exc}") from exc
        return normalized

    @staticmethod
    def _shareholding_rows(rows: list[dict[str, Any]], imported_at: datetime) -> list[dict[str, Any]]:
        ScreenerImportStore._validate_columns(rows, SHAREHOLDING_REQUIRED, "shareholding")
        normalized: list[dict[str, Any]] = []
        seen: dict[tuple[str, str], str] = {}
        for index, row in enumerate(rows, start=2):
            try:
                ticker = _ticker(row.get("ticker"))
                as_of_date = _date(row.get("as_of_date"), "as_of_date")
                if as_of_date > imported_at.date().isoformat():
                    raise ValueError("as_of_date cannot be in the future at import time")
                values = {
                    "promoter_pct": _percentage(row.get("promoter_pct"), "promoter_pct"),
                    "promoter_pledged_pct": _percentage(
                        row.get("promoter_pledged_pct") or row.get("pledge_pct"),
                        "promoter_pledged_pct",
                    ),
                    "fii_pct": _percentage(row.get("fii_pct"), "fii_pct"),
                    "dii_pct": _percentage(row.get("dii_pct"), "dii_pct"),
                    "mf_pct": _percentage(row.get("mf_pct"), "mf_pct"),
                    "public_pct": _percentage(row.get("public_pct"), "public_pct"),
                }
                if not any(value is not None for value in values.values()):
                    raise ValueError("at least one shareholding percentage is required")
                payload = json.dumps(values, sort_keys=True)
                key = (ticker, as_of_date)
                if key in seen and seen[key] != payload:
                    raise ValueError("duplicate row key has conflicting values")
                if key in seen:
                    continue
                seen[key] = payload
                normalized.append({"ticker": ticker, "as_of_date": as_of_date, "values": values})
            except ValueError as exc:
                raise ValueError(f"shareholding row {index}: {exc}") from exc
        return normalized

    def _import_rows(
        self,
        *,
        rows_by_kind: Mapping[str, list[dict[str, Any]]],
        source_path: Path,
        imported_at: datetime | None = None,
    ) -> dict[str, Any]:
        actual_imported_at = _utc(imported_at)
        source_hash = _file_hash(source_path)
        fundamentals = (
            self._fundamental_rows(rows_by_kind["fundamentals"], actual_imported_at)
            if "fundamentals" in rows_by_kind
            else []
        )
        shareholding = (
            self._shareholding_rows(rows_by_kind["shareholding"], actual_imported_at)
            if "shareholding" in rows_by_kind
            else []
        )
        if not fundamentals and not shareholding:
            raise ValueError("import contains no fundamentals or shareholding dataset")

        with self._lock, self._connect() as connection:
            existing = connection.execute(
                "SELECT imported_at FROM screener_import_files WHERE source_hash = ?",
                (source_hash,),
            ).fetchone()
            availability = existing["imported_at"] if existing else actual_imported_at.isoformat()
            connection.execute(
                "INSERT OR IGNORE INTO screener_import_files VALUES (?, ?, ?)",
                (source_hash, source_path.name, availability),
            )
            for row in fundamentals:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO screener_fundamentals (
                        ticker, period_end, period_type, scope, currency, value_scale,
                        values_json, imported_at, source_hash
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["ticker"], row["period_end"], row["period_type"], row["scope"],
                        row["currency"], row["value_scale"], json.dumps(row["values"], sort_keys=True),
                        availability, source_hash,
                    ),
                )
            for row in shareholding:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO screener_shareholding (
                        ticker, as_of_date, values_json, imported_at, source_hash
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (row["ticker"], row["as_of_date"], json.dumps(row["values"], sort_keys=True), availability, source_hash),
                )
        return {
            "source_hash": source_hash,
            "imported_at": availability,
            "fundamentals": len(fundamentals),
            "shareholding": len(shareholding),
            "idempotent": existing is not None,
        }

    def import_csv(
        self,
        path: str | Path,
        *,
        kind: str,
        imported_at: datetime | None = None,
    ) -> dict[str, Any]:
        source_path = Path(path).expanduser().resolve()
        normalized_kind = str(kind).strip().lower()
        if normalized_kind not in {"fundamentals", "shareholding"}:
            raise ValueError("CSV kind must be fundamentals or shareholding")
        with source_path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = [dict(row) for row in csv.DictReader(handle)]
        return self._import_rows(
            rows_by_kind={normalized_kind: rows},
            source_path=source_path,
            imported_at=imported_at,
        )

    def import_xlsx(
        self,
        path: str | Path,
        *,
        imported_at: datetime | None = None,
    ) -> dict[str, Any]:
        try:
            import openpyxl  # noqa: F401
        except ImportError as exc:
            raise RuntimeError("XLSX import requires the optional openpyxl dependency") from exc
        import pandas as pd

        source_path = Path(path).expanduser().resolve()
        sheets = pd.read_excel(source_path, sheet_name=None, engine="openpyxl", dtype=object)
        rows_by_kind: dict[str, list[dict[str, Any]]] = {}
        for kind in ("fundamentals", "shareholding"):
            matching = next((frame for name, frame in sheets.items() if str(name).strip().lower() == kind), None)
            if matching is not None:
                cleaned = matching.where(matching.notna(), None)
                rows_by_kind[kind] = [dict(row) for row in cleaned.to_dict(orient="records")]
        if not rows_by_kind:
            raise ValueError("XLSX requires a fundamentals and/or shareholding sheet")
        return self._import_rows(
            rows_by_kind=rows_by_kind,
            source_path=source_path,
            imported_at=imported_at,
        )

    def fundamental_history(
        self,
        ticker: str,
        known_by: str | date | datetime,
        *,
        period_type: str = "annual",
    ) -> list[ImportedFundamental]:
        cutoff = _known_by_date(known_by)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM screener_fundamentals
                WHERE ticker = ? AND period_type = ?
                  AND substr(imported_at, 1, 10) <= ? AND period_end <= ?
                ORDER BY period_end DESC,
                         CASE scope WHEN 'consolidated' THEN 0 ELSE 1 END,
                         imported_at DESC, row_id DESC
                """,
                (_ticker(ticker), period_type, cutoff, cutoff),
            ).fetchall()
        selected: dict[str, ImportedFundamental] = {}
        for row in rows:
            if row["period_end"] in selected:
                continue
            selected[row["period_end"]] = ImportedFundamental(
                ticker=row["ticker"],
                period_end=row["period_end"],
                period_type=row["period_type"],
                scope=row["scope"],
                currency=row["currency"],
                values=json.loads(row["values_json"]),
                imported_at=_utc(datetime.fromisoformat(row["imported_at"].replace("Z", "+00:00"))),
                source_hash=row["source_hash"],
            )
        return list(selected.values())

    def latest_shareholding(
        self,
        ticker: str,
        known_by: str | date | datetime,
    ) -> ImportedShareholding | None:
        cutoff = _known_by_date(known_by)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM screener_shareholding
                WHERE ticker = ? AND substr(imported_at, 1, 10) <= ? AND as_of_date <= ?
                ORDER BY as_of_date DESC, imported_at DESC, row_id DESC LIMIT 1
                """,
                (_ticker(ticker), cutoff, cutoff),
            ).fetchone()
        if row is None:
            return None
        return ImportedShareholding(
            ticker=row["ticker"],
            as_of_date=row["as_of_date"],
            values=json.loads(row["values_json"]),
            imported_at=_utc(datetime.fromisoformat(row["imported_at"].replace("Z", "+00:00"))),
            source_hash=row["source_hash"],
        )

    def status(self) -> dict[str, Any]:
        with self._connect() as connection:
            files = connection.execute("SELECT COUNT(*) AS count FROM screener_import_files").fetchone()["count"]
            fundamentals = connection.execute("SELECT COUNT(*) AS count FROM screener_fundamentals").fetchone()["count"]
            shareholding = connection.execute("SELECT COUNT(*) AS count FROM screener_shareholding").fetchone()["count"]
            latest = connection.execute("SELECT MAX(imported_at) AS value FROM screener_import_files").fetchone()["value"]
        return {
            "source": "authorized_operator_files",
            "files": int(files),
            "fundamental_rows": int(fundamentals),
            "shareholding_rows": int(shareholding),
            "latest_imported_at": latest,
        }


def _safe_ratio(numerator: Any, denominator: Any) -> float | None:
    if not isinstance(numerator, (int, float)) or not isinstance(denominator, (int, float)) or denominator == 0:
        return None
    return float(numerator) / float(denominator)


def _differs_by_more_than_ten_percent(primary: float, imported: float) -> bool:
    denominator = max(abs(float(primary)), 1e-12)
    return abs(float(imported) - float(primary)) / denominator > 0.10


def _refresh_snapshot_eligibility(snapshot: FundamentalSnapshot) -> None:
    """Reapply the existing runtime completeness rules after missing-value fills."""

    derived = snapshot.derived_metrics
    latest_values = {field: derived.get(field) for field in CORE_FIELDS}
    snapshot.missing_fields = [field for field, value in latest_values.items() if value is None]
    reasons: list[str] = []
    revenue = derived.get("annual_revenue")
    revenue_points = (
        sum(1 for value in revenue.values() if isinstance(value, (int, float)))
        if isinstance(revenue, dict)
        else 0
    )
    if revenue_points < MIN_ANNUAL_REVENUE_POINTS:
        reasons.append("Fewer than 3 annual revenue points are available.")
    equity = derived.get("latest_equity")
    if not isinstance(equity, (int, float)) or equity <= 0:
        reasons.append("Missing or non-positive equity blocks ROE-style analysis.")
    missing_ratio = len(snapshot.missing_fields) / float(len(CORE_FIELDS))
    if missing_ratio > MAX_CORE_MISSING_RATIO:
        reasons.append("More than 35% of core fields are missing.")
    snapshot.eligibility_reasons = reasons
    snapshot.eligibility_status = "ELIGIBLE" if not reasons else "INCOMPLETE"

    statement_periods = [
        str(period)
        for period, value in (revenue.items() if isinstance(revenue, dict) else ())
        if isinstance(value, (int, float))
    ]
    if statement_periods:
        snapshot.fiscal_period_end = max(statement_periods)
    completeness_score = max(0.0, 100.0 * (1.0 - missing_ratio))
    freshness_penalty = 0.0
    try:
        age_days = (
            datetime.fromisoformat(snapshot.as_of_date[:10]).date()
            - datetime.fromisoformat(snapshot.fiscal_period_end[:10]).date()
        ).days
    except (TypeError, ValueError):
        age_days = None
    if age_days is not None and age_days > 540:
        freshness_penalty = 25.0
    elif age_days is not None and age_days > 365:
        freshness_penalty = 10.0
    snapshot.data_quality_score = round(max(0.0, completeness_score - freshness_penalty), 2)


def merge_snapshot_with_import(
    snapshot: FundamentalSnapshot,
    store: ScreenerImportStore,
    *,
    known_by: str | date | datetime | None = None,
) -> tuple[FundamentalSnapshot, list[str]]:
    """Fill only missing yfinance values; populated values remain authoritative."""

    cutoff = known_by or snapshot.as_of_date
    history = store.fundamental_history(snapshot.ticker, cutoff, period_type="annual")
    if not history:
        return snapshot, []
    merged = copy.deepcopy(snapshot)
    derived = merged.derived_metrics
    diagnostics: list[str] = []
    fallback_fields: set[str] = set()
    original_derived = snapshot.derived_metrics
    original_market_cap = original_derived.get("market_cap")
    original_roe = _safe_ratio(
        original_derived.get("latest_net_income"),
        original_derived.get("latest_equity"),
    )
    original_de = _safe_ratio(
        original_derived.get("latest_total_debt"),
        original_derived.get("latest_equity"),
    )

    latest_import = history[0]
    for imported in reversed(history):
        for source_field, series_field in SERIES_MAP.items():
            value = imported.values.get(source_field)
            if value is None:
                continue
            series = derived.setdefault(series_field, {})
            if not isinstance(series, dict):
                continue
            if series.get(imported.period_end) is None:
                series[imported.period_end] = value
                fallback_fields.add(f"{series_field}:{imported.period_end}")

    for series_field in SERIES_MAP.values():
        series = derived.get(series_field)
        if isinstance(series, dict):
            derived[series_field] = dict(sorted(series.items(), reverse=True))

    # Latest fields are filled from the newest available imported annual row.
    # Each fill is recorded in field_provenance as tier 3, so a value sourced
    # from an operator file is never mistaken for one the provider supplied.
    provenance = dict(merged.field_provenance or {})
    import_known_by = latest_import.imported_at.date().isoformat()
    for source_field, latest_field in LATEST_MAP.items():
        imported_value = latest_import.values.get(source_field)
        if derived.get(latest_field) is None and imported_value is not None:
            derived[latest_field] = imported_value
            fallback_fields.add(latest_field)
            provenance[latest_field] = {
                "field": latest_field,
                "source": SOURCE_OPERATOR_IMPORT,
                "period_end": latest_import.period_end,
                "known_by_date": import_known_by,
                "tier": TIER_OPERATOR_IMPORT,
                "basis": BASIS_OPERATOR_IMPORT,
                "periods_used": 1,
            }
    merged.field_provenance = provenance

    imported_market_cap = latest_import.values.get("market_cap")
    if isinstance(original_market_cap, (int, float)) and isinstance(imported_market_cap, (int, float)):
        if _differs_by_more_than_ten_percent(original_market_cap, imported_market_cap):
            diagnostics.append("screener_import: market_cap differs from yfinance by more than 10%; yfinance retained")
    elif original_market_cap is None and imported_market_cap is not None:
        derived["market_cap"] = imported_market_cap
        fallback_fields.add("market_cap")

    imported_roe = latest_import.values.get("roe")
    if original_roe is not None and isinstance(imported_roe, (int, float)):
        if _differs_by_more_than_ten_percent(original_roe, imported_roe):
            diagnostics.append("screener_import: roe differs from yfinance inputs by more than 10%; yfinance retained")
    elif _safe_ratio(derived.get("latest_net_income"), derived.get("latest_equity")) is None and imported_roe is not None:
        derived["roe_fallback"] = imported_roe
        fallback_fields.add("roe_fallback")

    imported_de = latest_import.values.get("debt_to_equity")
    if original_de is not None and isinstance(imported_de, (int, float)):
        if _differs_by_more_than_ten_percent(original_de, imported_de):
            diagnostics.append("screener_import: debt_to_equity differs from yfinance inputs by more than 10%; yfinance retained")
    elif _safe_ratio(derived.get("latest_total_debt"), derived.get("latest_equity")) is None and imported_de is not None:
        derived["debt_to_equity_fallback"] = imported_de
        fallback_fields.add("debt_to_equity_fallback")

    imported_raw = merged.raw_statements.setdefault("screener_import_fallback", {})
    for item in history:
        imported_raw[item.period_end] = dict(item.values)
    _refresh_snapshot_eligibility(merged)
    if fallback_fields:
        merged.source_version = "yfinance+screener_import_fallback"
    merged.source_freshness = dict(merged.source_freshness)
    merged.source_freshness["screener_import"] = {
        "imported_at": latest_import.imported_at.isoformat(),
        "source_hash": latest_import.source_hash,
        "fallback_fields": sorted(fallback_fields),
        "diagnostics": list(diagnostics),
    }
    # Keep the persisted copy in step: SnapshotStore rehydrates provenance from
    # source_freshness, so a merge that skipped this would survive in memory but
    # lose its tier-3 attribution on reload.
    merged.source_freshness["field_provenance"] = dict(merged.field_provenance or {})
    return merged, diagnostics


def apply_imported_shareholding(
    overlay: OwnershipRiskOverlay,
    imported: ImportedShareholding | None,
) -> OwnershipRiskOverlay:
    """Use imported ownership only when no official ownership snapshot exists."""

    if imported is None or overlay.latest_filing_date is not None:
        return overlay
    values = imported.values
    diagnostics = tuple(
        (*overlay.diagnostics, "ownership: authorized import fallback; availability is the actual import date")
    )
    return replace(
        overlay,
        latest_as_of_date=imported.as_of_date,
        latest_filing_date=imported.imported_at.date().isoformat(),
        promoter_pct=values.get("promoter_pct"),
        promoter_pledge_pct=values.get("promoter_pledged_pct"),
        diagnostics=diagnostics,
    )
