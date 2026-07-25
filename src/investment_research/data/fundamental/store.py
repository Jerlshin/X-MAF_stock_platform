"""SQLite-backed storage for raw and derived fundamental snapshots."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterable, List, Optional

from investment_research.data.fundamental.schemas import FundamentalSnapshot


class SnapshotStore:
    """Persists raw and derived snapshots separately."""

    def __init__(self, db_path: str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS raw_fundamental_snapshots (
                    ticker TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    market TEXT NOT NULL,
                    currency TEXT,
                    sector TEXT,
                    industry TEXT,
                    fiscal_period_end TEXT,
                    raw_statements_json TEXT NOT NULL,
                    missing_fields_json TEXT NOT NULL,
                    eligibility_status TEXT NOT NULL,
                    eligibility_reasons_json TEXT NOT NULL,
                    source_freshness_json TEXT NOT NULL,
                    source_version TEXT NOT NULL,
                    PRIMARY KEY (ticker, as_of_date)
                );

                CREATE TABLE IF NOT EXISTS derived_fundamental_snapshots (
                    ticker TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    market TEXT NOT NULL,
                    currency TEXT,
                    sector TEXT,
                    industry TEXT,
                    fiscal_period_end TEXT,
                    derived_metrics_json TEXT NOT NULL,
                    data_quality_score REAL NOT NULL,
                    missing_fields_json TEXT NOT NULL,
                    eligibility_status TEXT NOT NULL,
                    eligibility_reasons_json TEXT NOT NULL,
                    source_freshness_json TEXT NOT NULL,
                    source_version TEXT NOT NULL,
                    PRIMARY KEY (ticker, as_of_date)
                );

                CREATE TABLE IF NOT EXISTS benchmark_snapshots (
                    market TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    close REAL,
                    meta_json TEXT NOT NULL,
                    PRIMARY KEY (market, as_of_date)
                );
                """
            )

    def save_snapshot(self, snapshot: FundamentalSnapshot) -> None:
        payload = snapshot.to_dict()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO raw_fundamental_snapshots (
                    ticker, as_of_date, market, currency, sector, industry, fiscal_period_end,
                    raw_statements_json, missing_fields_json, eligibility_status,
                    eligibility_reasons_json, source_freshness_json, source_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.ticker,
                    snapshot.as_of_date,
                    snapshot.market,
                    snapshot.currency,
                    snapshot.sector,
                    snapshot.industry,
                    snapshot.fiscal_period_end,
                    json.dumps(snapshot.raw_statements, sort_keys=True),
                    json.dumps(snapshot.missing_fields, sort_keys=True),
                    snapshot.eligibility_status,
                    json.dumps(snapshot.eligibility_reasons, sort_keys=True),
                    json.dumps(snapshot.source_freshness, sort_keys=True),
                    snapshot.source_version,
                ),
            )
            connection.execute(
                """
                INSERT OR REPLACE INTO derived_fundamental_snapshots (
                    ticker, as_of_date, market, currency, sector, industry, fiscal_period_end,
                    derived_metrics_json, data_quality_score, missing_fields_json,
                    eligibility_status, eligibility_reasons_json, source_freshness_json,
                    source_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.ticker,
                    snapshot.as_of_date,
                    snapshot.market,
                    snapshot.currency,
                    snapshot.sector,
                    snapshot.industry,
                    snapshot.fiscal_period_end,
                    json.dumps(snapshot.derived_metrics, sort_keys=True),
                    snapshot.data_quality_score,
                    json.dumps(snapshot.missing_fields, sort_keys=True),
                    snapshot.eligibility_status,
                    json.dumps(snapshot.eligibility_reasons, sort_keys=True),
                    json.dumps(snapshot.source_freshness, sort_keys=True),
                    snapshot.source_version,
                ),
            )

    def save_benchmark(
        self,
        market: str,
        symbol: str,
        as_of_date: str,
        close: Optional[float],
        meta: Optional[dict] = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO benchmark_snapshots (
                    market, symbol, as_of_date, close, meta_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (market, symbol, as_of_date, close, json.dumps(meta or {}, sort_keys=True)),
            )

    def load_snapshot(self, ticker: str, as_of_date: str) -> Optional[FundamentalSnapshot]:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT d.*, r.raw_statements_json
                FROM derived_fundamental_snapshots d
                JOIN raw_fundamental_snapshots r
                  ON d.ticker = r.ticker AND d.as_of_date = r.as_of_date
                WHERE d.ticker = ? AND d.as_of_date = ?
                """,
                (ticker, as_of_date),
            ).fetchone()
        if row is None:
            return None
        source_freshness = json.loads(row["source_freshness_json"])
        fiscal_period_end = row["fiscal_period_end"] or ""
        return FundamentalSnapshot.from_dict(
            {
                "ticker": row["ticker"],
                "market": row["market"],
                "currency": row["currency"] or "",
                "sector": row["sector"] or "",
                "industry": row["industry"] or "",
                "as_of_date": row["as_of_date"],
                "fiscal_period_end": fiscal_period_end,
                "raw_statements": json.loads(row["raw_statements_json"]),
                "derived_metrics": json.loads(row["derived_metrics_json"]),
                "missing_fields": json.loads(row["missing_fields_json"]),
                "eligibility_status": row["eligibility_status"],
                "eligibility_reasons": json.loads(row["eligibility_reasons_json"]),
                "source_freshness": source_freshness,
                "source_version": row["source_version"],
                "data_quality_score": row["data_quality_score"],
                # Rehydrated from source_freshness so snapshots written before
                # the interim overlay existed still load, defaulting to the
                # audited annual basis they were scored on.
                "statement_basis": source_freshness.get("statement_basis")
                or "audited_annual",
                "effective_statement_age_days": source_freshness.get(
                    "effective_statement_age_days",
                    source_freshness.get("annual_statement_age_days"),
                ),
                "effective_period_end": source_freshness.get("effective_period_end")
                or fiscal_period_end,
                "field_provenance": source_freshness.get("field_provenance") or {},
            }
        )

    def load_latest_snapshots(
        self,
        tickers: Optional[Iterable[str]] = None,
        *,
        known_by: str | None = None,
    ) -> List[FundamentalSnapshot]:
        ticker_filter = list(tickers or [])
        sql = """
            SELECT d.ticker, MAX(d.as_of_date) AS latest_date
            FROM derived_fundamental_snapshots d
        """
        params: List[str] = []
        predicates: list[str] = []
        if ticker_filter:
            placeholders = ", ".join("?" for _ in ticker_filter)
            predicates.append(f"d.ticker IN ({placeholders})")
            params.extend(ticker_filter)
        if known_by is not None:
            predicates.append("d.as_of_date <= ?")
            params.append(str(known_by)[:10])
        if predicates:
            sql += " WHERE " + " AND ".join(predicates)
        sql += " GROUP BY d.ticker"

        with self._connect() as connection:
            latest_rows = connection.execute(sql, params).fetchall()
        snapshots = []
        for row in latest_rows:
            snapshot = self.load_snapshot(row["ticker"], row["latest_date"])
            if snapshot is not None:
                snapshots.append(snapshot)
        return snapshots

    def load_latest_snapshot(
        self,
        ticker: str,
        *,
        known_by: str | None = None,
    ) -> Optional[FundamentalSnapshot]:
        """Load the newest snapshot that was available by a decision date."""

        sql = """
            SELECT MAX(as_of_date) AS latest_date
            FROM derived_fundamental_snapshots
            WHERE ticker = ?
        """
        params: list[str] = [ticker]
        if known_by is not None:
            sql += " AND as_of_date <= ?"
            params.append(str(known_by)[:10])
        with self._connect() as connection:
            row = connection.execute(sql, params).fetchone()
        if row is None or row["latest_date"] is None:
            return None
        return self.load_snapshot(ticker, str(row["latest_date"]))
