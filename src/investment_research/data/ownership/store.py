"""SQLite persistence with filing-date-aware point-in-time ownership queries."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import fields
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Sequence, TypeVar

from investment_research.data.ownership.schemas import (
    DealEvent,
    InsiderTransaction,
    InstitutionalHolding,
    OwnershipSnapshot,
)


Record = TypeVar("Record", OwnershipSnapshot, DealEvent, InsiderTransaction, InstitutionalHolding)


SCHEMA = """
CREATE TABLE IF NOT EXISTS ownership_snapshots (
    ticker TEXT NOT NULL,
    market TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    filing_date TEXT NOT NULL,
    promoter_pct REAL,
    promoter_pledged_pct REAL,
    fii_pct REAL,
    dii_pct REAL,
    mf_pct REAL,
    public_pct REAL,
    institutional_pct REAL,
    source TEXT NOT NULL,
    source_document_url TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (ticker, as_of_date, filing_date, source)
);
CREATE INDEX IF NOT EXISTS idx_ownership_pit
    ON ownership_snapshots (ticker, filing_date DESC, as_of_date DESC);

CREATE TABLE IF NOT EXISTS deal_events (
    source_id TEXT NOT NULL,
    ticker TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    client_name TEXT NOT NULL,
    buy_sell TEXT NOT NULL,
    quantity REAL NOT NULL,
    price REAL NOT NULL,
    deal_type TEXT NOT NULL,
    exchange TEXT NOT NULL,
    source TEXT NOT NULL,
    source_document_url TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_deals_pit ON deal_events (ticker, trade_date DESC);

CREATE TABLE IF NOT EXISTS insider_transactions (
    source_id TEXT NOT NULL,
    ticker TEXT NOT NULL,
    transaction_date TEXT NOT NULL,
    filing_date TEXT NOT NULL,
    insider_name TEXT NOT NULL,
    role TEXT NOT NULL,
    transaction_code TEXT NOT NULL,
    shares REAL NOT NULL,
    acquisition_disposition TEXT NOT NULL,
    price REAL,
    shares_after REAL,
    source TEXT NOT NULL,
    source_document_url TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_insiders_pit
    ON insider_transactions (ticker, filing_date DESC, transaction_date DESC);

CREATE TABLE IF NOT EXISTS institutional_holdings (
    source_id TEXT NOT NULL,
    ticker TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    filing_date TEXT NOT NULL,
    institution_name TEXT NOT NULL,
    manager_cik TEXT NOT NULL,
    cusip TEXT NOT NULL,
    shares REAL NOT NULL,
    value_usd REAL NOT NULL,
    source TEXT NOT NULL,
    source_document_url TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_institutional_pit
    ON institutional_holdings (ticker, filing_date DESC, as_of_date DESC);
"""


TABLE_BY_TYPE = {
    OwnershipSnapshot: "ownership_snapshots",
    DealEvent: "deal_events",
    InsiderTransaction: "insider_transactions",
    InstitutionalHolding: "institutional_holdings",
}


def _iso_date(value: str | date | datetime) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return datetime.fromisoformat(str(value)[:10]).date().isoformat()


class OwnershipStore:
    """Small auditable store whose reads always filter on availability dates."""

    def __init__(self, path: str | Path):
        self.path = str(Path(path).expanduser().resolve())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as connection:
            connection.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _columns(record_type: type[Record]) -> tuple[str, ...]:
        return tuple(item.name for item in fields(record_type))

    def save(self, record: Record) -> None:
        self.save_many([record])

    def save_many(self, records: Iterable[Record]) -> int:
        items = list(records)
        if not items:
            return 0
        with self._lock, self._connect() as connection:
            for record in items:
                record_type = type(record)
                table = TABLE_BY_TYPE.get(record_type)
                if table is None:
                    raise TypeError(f"Unsupported ownership record: {record_type!r}")
                columns = self._columns(record_type)
                placeholders = ", ".join("?" for _ in columns)
                connection.execute(
                    f"INSERT OR REPLACE INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
                    [getattr(record, column) for column in columns],
                )
        return len(items)

    @staticmethod
    def _materialize(record_type: type[Record], row: sqlite3.Row) -> Record:
        columns = OwnershipStore._columns(record_type)
        return record_type(**{column: row[column] for column in columns})

    def ownership_history(
        self,
        ticker: str,
        decision_date: str | date | datetime,
        *,
        limit: int = 8,
    ) -> list[OwnershipSnapshot]:
        if limit < 1:
            return []
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM ownership_snapshots
                WHERE ticker = ? AND filing_date <= ?
                ORDER BY filing_date DESC, as_of_date DESC
                LIMIT ?
                """,
                (ticker.strip().upper(), _iso_date(decision_date), int(limit)),
            ).fetchall()
        return [self._materialize(OwnershipSnapshot, row) for row in rows]

    def latest_ownership(
        self,
        ticker: str,
        decision_date: str | date | datetime,
    ) -> OwnershipSnapshot | None:
        history = self.ownership_history(ticker, decision_date, limit=1)
        return history[0] if history else None

    def recent_deals(
        self,
        ticker: str,
        decision_date: str | date | datetime,
        *,
        lookback_days: int = 30,
    ) -> list[DealEvent]:
        if lookback_days < 1:
            raise ValueError("lookback_days must be positive")
        end = datetime.fromisoformat(_iso_date(decision_date)).date()
        start = (end - timedelta(days=lookback_days)).isoformat()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM deal_events
                WHERE ticker = ? AND trade_date >= ? AND trade_date <= ?
                ORDER BY trade_date DESC, source_id DESC
                """,
                (ticker.strip().upper(), start, end.isoformat()),
            ).fetchall()
        return [self._materialize(DealEvent, row) for row in rows]

    def recent_insider_transactions(
        self,
        ticker: str,
        decision_date: str | date | datetime,
        *,
        lookback_days: int = 90,
    ) -> list[InsiderTransaction]:
        if lookback_days < 1:
            raise ValueError("lookback_days must be positive")
        end = datetime.fromisoformat(_iso_date(decision_date)).date()
        start = (end - timedelta(days=lookback_days)).isoformat()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM insider_transactions
                WHERE ticker = ?
                  AND transaction_date >= ? AND transaction_date <= ?
                  AND filing_date <= ?
                ORDER BY filing_date DESC, transaction_date DESC
                """,
                (ticker.strip().upper(), start, end.isoformat(), end.isoformat()),
            ).fetchall()
        return [self._materialize(InsiderTransaction, row) for row in rows]

    def institutional_history(
        self,
        ticker: str,
        decision_date: str | date | datetime,
        *,
        limit: int = 200,
    ) -> list[InstitutionalHolding]:
        if limit < 1:
            return []
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM institutional_holdings
                WHERE ticker = ? AND filing_date <= ?
                ORDER BY filing_date DESC, as_of_date DESC
                LIMIT ?
                """,
                (ticker.strip().upper(), _iso_date(decision_date), int(limit)),
            ).fetchall()
        return [self._materialize(InstitutionalHolding, row) for row in rows]

    def point_in_time_evidence(
        self,
        ticker: str,
        decision_date: str | date | datetime,
        *,
        ownership_limit: int = 32,
        deal_lookback_days: int = 30,
        insider_lookback_days: int = 90,
        institutional_limit: int = 100_000,
    ) -> dict[str, list[Record]]:
        """Read all model-feature evidence with one SQLite connection.

        Historical panels can contain hundreds of thousands of ticker/date
        rows. Reusing one connection for the four bounded PIT queries avoids
        connection churn while preserving the exact availability predicates of
        the public query methods.
        """

        if min(ownership_limit, deal_lookback_days, insider_lookback_days, institutional_limit) < 1:
            raise ValueError("point-in-time evidence limits and lookbacks must be positive")
        normalized_ticker = ticker.strip().upper()
        decision = datetime.fromisoformat(_iso_date(decision_date)).date()
        deal_start = (decision - timedelta(days=deal_lookback_days)).isoformat()
        insider_start = (decision - timedelta(days=insider_lookback_days)).isoformat()
        cutoff = decision.isoformat()
        with self._connect() as connection:
            snapshot_rows = connection.execute(
                """
                SELECT * FROM ownership_snapshots
                WHERE ticker = ? AND filing_date <= ?
                ORDER BY filing_date DESC, as_of_date DESC
                LIMIT ?
                """,
                (normalized_ticker, cutoff, int(ownership_limit)),
            ).fetchall()
            deal_rows = connection.execute(
                """
                SELECT * FROM deal_events
                WHERE ticker = ? AND trade_date >= ? AND trade_date <= ?
                ORDER BY trade_date DESC, source_id DESC
                """,
                (normalized_ticker, deal_start, cutoff),
            ).fetchall()
            insider_rows = connection.execute(
                """
                SELECT * FROM insider_transactions
                WHERE ticker = ?
                  AND transaction_date >= ? AND transaction_date <= ?
                  AND filing_date <= ?
                ORDER BY filing_date DESC, transaction_date DESC
                """,
                (normalized_ticker, insider_start, cutoff, cutoff),
            ).fetchall()
            holding_rows = connection.execute(
                """
                SELECT * FROM institutional_holdings
                WHERE ticker = ? AND filing_date <= ?
                ORDER BY filing_date DESC, as_of_date DESC
                LIMIT ?
                """,
                (normalized_ticker, cutoff, int(institutional_limit)),
            ).fetchall()
        return {
            "snapshots": [self._materialize(OwnershipSnapshot, row) for row in snapshot_rows],
            "deals": [self._materialize(DealEvent, row) for row in deal_rows],
            "insiders": [self._materialize(InsiderTransaction, row) for row in insider_rows],
            "holdings": [self._materialize(InstitutionalHolding, row) for row in holding_rows],
        }

    def coverage_status(
        self,
        decision_date: str | date | datetime,
        *,
        tickers: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Return an auditable, point-in-time coverage snapshot for operators."""

        decision = _iso_date(decision_date)
        normalized_tickers = list(
            dict.fromkeys(str(ticker).strip().upper() for ticker in tickers if str(ticker).strip())
        )
        table_filters = {
            "ownership_snapshots": ("filing_date", decision),
            "deal_events": ("trade_date", decision),
            "insider_transactions": ("filing_date", decision),
            "institutional_holdings": ("filing_date", decision),
        }
        tables: dict[str, dict[str, Any]] = {}
        with self._connect() as connection:
            for table, (availability_column, cutoff) in table_filters.items():
                row = connection.execute(
                    f"""
                    SELECT COUNT(*) AS record_count,
                           COUNT(DISTINCT ticker) AS ticker_count,
                           MAX({availability_column}) AS latest_available_date,
                           MAX(ingested_at) AS latest_ingested_at
                    FROM {table}
                    WHERE {availability_column} <= ?
                    """,
                    (cutoff,),
                ).fetchone()
                tables[table] = {
                    "record_count": int(row["record_count"] or 0),
                    "ticker_count": int(row["ticker_count"] or 0),
                    "latest_available_date": row["latest_available_date"],
                    "latest_ingested_at": row["latest_ingested_at"],
                }

            per_ticker: dict[str, dict[str, Any]] = {}
            for ticker in normalized_tickers:
                ticker_status: dict[str, Any] = {}
                for table, (availability_column, cutoff) in table_filters.items():
                    row = connection.execute(
                        f"""
                        SELECT COUNT(*) AS record_count,
                               MAX({availability_column}) AS latest_available_date
                        FROM {table}
                        WHERE ticker = ? AND {availability_column} <= ?
                        """,
                        (ticker, cutoff),
                    ).fetchone()
                    ticker_status[table] = {
                        "record_count": int(row["record_count"] or 0),
                        "latest_available_date": row["latest_available_date"],
                    }
                ticker_status["has_any_evidence"] = any(
                    item["record_count"] > 0
                    for item in ticker_status.values()
                    if isinstance(item, dict)
                )
                per_ticker[ticker] = ticker_status

        return {
            "db": self.path,
            "decision_date": decision,
            "tables": tables,
            "requested_tickers": per_ticker,
        }
