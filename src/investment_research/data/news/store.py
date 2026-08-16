"""SQLite storage for point-in-time news, query coverage, and EXA budgets."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from investment_research.platform.paths import CACHE_ROOT


DEFAULT_NEWS_DB_PATH = CACHE_ROOT / "news_live.sqlite"
DEFAULT_DAILY_BUDGET_USD = 1.00
DEFAULT_RESERVATION_USD = 0.01
MAX_ARTICLE_TEXT_CHARS = 4_000
MAX_PROVIDER_METADATA_CHARS = 4_000
TRACKING_PARAMETERS = {
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "source",
}


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS news_articles (
    url_hash TEXT PRIMARY KEY,
    canonical_url TEXT NOT NULL,
    original_url TEXT NOT NULL,
    domain TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    highlights_json TEXT NOT NULL,
    published_at TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    provider_name TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    provider_metadata_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_news_article_dates
    ON news_articles (published_at DESC, first_seen_at);

CREATE TABLE IF NOT EXISTS news_article_tickers (
    url_hash TEXT NOT NULL,
    ticker TEXT NOT NULL,
    matched_alias TEXT,
    first_query_class TEXT NOT NULL,
    credibility REAL NOT NULL,
    salience REAL NOT NULL,
    is_english INTEGER NOT NULL,
    is_substantive INTEGER NOT NULL,
    contains_financial_keywords INTEGER NOT NULL,
    entity_distinctiveness TEXT,
    PRIMARY KEY (url_hash, ticker),
    FOREIGN KEY (url_hash) REFERENCES news_articles(url_hash) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_news_ticker_lookup
    ON news_article_tickers (ticker, url_hash);

CREATE TABLE IF NOT EXISTS news_query_checkpoints (
    checkpoint_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    query_class TEXT NOT NULL,
    query_version TEXT NOT NULL,
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    last_attempt_at TEXT NOT NULL,
    last_success_at TEXT,
    next_eligible_utc_day TEXT,
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_news_checkpoint_coverage
    ON news_query_checkpoints (
        ticker, query_class, query_version, status, last_success_at DESC
    );

CREATE TABLE IF NOT EXISTS news_fetch_log (
    fetch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempted_at TEXT NOT NULL,
    ticker TEXT NOT NULL,
    query_class TEXT NOT NULL,
    query_version TEXT NOT NULL,
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    request_id TEXT NOT NULL,
    returned_count INTEGER NOT NULL,
    accepted_count INTEGER NOT NULL,
    new_count INTEGER NOT NULL,
    discard_reasons_json TEXT NOT NULL,
    cost_usd REAL,
    cache_hit INTEGER NOT NULL,
    duration_ms REAL NOT NULL,
    status TEXT NOT NULL,
    error TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_news_fetch_day
    ON news_fetch_log (attempted_at, ticker, query_class);

CREATE TABLE IF NOT EXISTS news_budget_ledger (
    reservation_id TEXT PRIMARY KEY,
    utc_day TEXT NOT NULL,
    ticker TEXT NOT NULL,
    query_class TEXT NOT NULL,
    reserved_usd REAL NOT NULL,
    charged_usd REAL NOT NULL,
    settled_cost_usd REAL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    settled_at TEXT,
    warning TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_news_budget_day
    ON news_budget_ledger (utc_day, status);
"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def iso_utc(value: datetime) -> str:
    return ensure_utc(value).isoformat()


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return ensure_utc(parsed)


def canonicalize_url(url: str) -> str:
    """Return a stable, tracking-free HTTP(S) URL suitable for hashing."""

    try:
        parsed = urlsplit(str(url or "").strip())
    except ValueError as exc:
        raise ValueError("article URL is invalid") from exc
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("article URL must be a safe HTTP(S) URL")
    host = parsed.hostname.encode("idna").decode("ascii").lower().removeprefix("www.")
    port = parsed.port
    if port and not (scheme == "http" and port == 80) and not (scheme == "https" and port == 443):
        host = f"{host}:{port}"
    # HTTP and HTTPS variants represent the same publisher resource for dedup.
    scheme = "https"
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    parameters = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.casefold()
        if lowered.startswith("utm_") or lowered in TRACKING_PARAMETERS:
            continue
        parameters.append((key, value))
    parameters.sort()
    return urlunsplit((scheme, host, path, urlencode(parameters, doseq=True), ""))


def url_hash(url: str) -> str:
    return hashlib.sha256(canonicalize_url(url).encode("utf-8")).hexdigest()


def configured_daily_budget(value: Any = None) -> tuple[float | None, str]:
    raw = os.getenv("EXA_DAILY_BUDGET_USD", str(DEFAULT_DAILY_BUDGET_USD)) if value is None else value
    try:
        parsed = float(raw)
    except (TypeError, ValueError):
        return None, "EXA_DAILY_BUDGET_USD is invalid; paid calls are disabled"
    if not math.isfinite(parsed) or parsed < 0:
        return None, "EXA_DAILY_BUDGET_USD must be a finite non-negative value; paid calls are disabled"
    return parsed, ""


@dataclass(frozen=True)
class NewsArticle:
    url_hash: str
    canonical_url: str
    domain: str
    title: str
    body: str
    highlights: tuple[str, ...]
    published_at: datetime
    first_seen_at: datetime
    last_seen_at: datetime
    provider_name: str
    provider_id: str
    ticker: str
    matched_alias: str | None
    first_query_class: str
    credibility: float
    salience: float
    is_english: bool
    is_substantive: bool
    contains_financial_keywords: bool
    entity_distinctiveness: str | None
    provider_metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def summary(self) -> str:
        """Exa-generated abstractive summary when it was requested and stored."""
        value = self.provider_metadata.get("summary") if self.provider_metadata else None
        return str(value or "").strip()


@dataclass(frozen=True)
class BudgetReservation:
    reservation_id: str
    utc_day: str
    reserved_usd: float


class NewsStore:
    """Idempotent news store with PIT reads and auditable query coverage."""

    def __init__(self, path: str | Path = DEFAULT_NEWS_DB_PATH, *, read_only: bool = False):
        self.path = str(Path(path).expanduser().resolve())
        self.read_only = bool(read_only)
        self._lock = threading.RLock()
        if self.read_only:
            # Reader-only handle (used by the report digest). It must never create
            # or migrate the schema, so it works even on a read-only filesystem
            # and never contends with the writer's connection.
            return
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(SCHEMA)

    @classmethod
    def open_readonly(cls, path: str | Path = DEFAULT_NEWS_DB_PATH) -> "NewsStore":
        """Open an existing store for reads only, without touching the schema."""

        return cls(path, read_only=True)

    def _connect(self) -> sqlite3.Connection:
        if self.read_only:
            # ``immutable=1`` reads the main database file directly without
            # touching the WAL shared-memory index, which a plain ``mode=ro``
            # handle cannot create on a read-only or networked filesystem
            # ("attempt to write a readonly database"). Safe because the digest
            # runs after ingestion has finished writing.
            connection = sqlite3.connect(
                f"file:{Path(self.path).as_posix()}?immutable=1",
                uri=True,
                timeout=10,
            )
        else:
            connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        if not self.read_only:
            connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def upsert_article(
        self,
        *,
        url: str,
        domain: str,
        title: str,
        body: str,
        highlights: tuple[str, ...] = (),
        published_at: datetime,
        ticker: str,
        matched_alias: str | None,
        query_class: str,
        credibility: float,
        salience: float,
        is_english: bool,
        is_substantive: bool,
        contains_financial_keywords: bool,
        entity_distinctiveness: str | None,
        provider_name: str,
        provider_id: str,
        provider_metadata: Mapping[str, Any] | None = None,
        seen_at: datetime | None = None,
    ) -> tuple[str, bool]:
        canonical = canonicalize_url(url)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        seen = ensure_utc(seen_at or utc_now())
        bounded_body = str(body or "").strip()[:MAX_ARTICLE_TEXT_CHARS]
        bounded_highlights = tuple(str(item).strip()[:2_000] for item in highlights if str(item).strip())
        metadata_json = json.dumps(provider_metadata or {}, sort_keys=True, default=str)
        if len(metadata_json) > MAX_PROVIDER_METADATA_CHARS:
            metadata_json = json.dumps({"truncated": True}, sort_keys=True)
        with self._lock, self._connect() as connection:
            existing = connection.execute(
                "SELECT 1 FROM news_articles WHERE url_hash = ?",
                (digest,),
            ).fetchone()
            connection.execute(
                """
                INSERT INTO news_articles (
                    url_hash, canonical_url, original_url, domain, title, body,
                    highlights_json, published_at, first_seen_at, last_seen_at,
                    provider_name, provider_id, provider_metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url_hash) DO UPDATE SET
                    original_url=excluded.original_url,
                    domain=excluded.domain,
                    title=CASE WHEN LENGTH(excluded.title) > LENGTH(news_articles.title)
                               THEN excluded.title ELSE news_articles.title END,
                    body=CASE WHEN LENGTH(excluded.body) > LENGTH(news_articles.body)
                              THEN excluded.body ELSE news_articles.body END,
                    highlights_json=CASE
                        WHEN LENGTH(excluded.highlights_json) > LENGTH(news_articles.highlights_json)
                        THEN excluded.highlights_json ELSE news_articles.highlights_json END,
                    last_seen_at=excluded.last_seen_at,
                    provider_metadata_json=CASE
                        WHEN LENGTH(excluded.provider_metadata_json) > LENGTH(news_articles.provider_metadata_json)
                        THEN excluded.provider_metadata_json ELSE news_articles.provider_metadata_json END
                """,
                (
                    digest,
                    canonical,
                    str(url).strip(),
                    str(domain).strip().lower().removeprefix("www."),
                    " ".join(str(title or "").split()),
                    bounded_body,
                    json.dumps(bounded_highlights, ensure_ascii=False),
                    iso_utc(published_at),
                    iso_utc(seen),
                    iso_utc(seen),
                    str(provider_name),
                    str(provider_id),
                    metadata_json,
                ),
            )
            connection.execute(
                """
                INSERT INTO news_article_tickers (
                    url_hash, ticker, matched_alias, first_query_class, credibility,
                    salience, is_english, is_substantive, contains_financial_keywords,
                    entity_distinctiveness
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url_hash, ticker) DO UPDATE SET
                    matched_alias=COALESCE(news_article_tickers.matched_alias, excluded.matched_alias),
                    credibility=MAX(news_article_tickers.credibility, excluded.credibility),
                    salience=MAX(news_article_tickers.salience, excluded.salience),
                    is_english=MAX(news_article_tickers.is_english, excluded.is_english),
                    is_substantive=MAX(news_article_tickers.is_substantive, excluded.is_substantive),
                    contains_financial_keywords=MAX(
                        news_article_tickers.contains_financial_keywords,
                        excluded.contains_financial_keywords
                    ),
                    entity_distinctiveness=COALESCE(
                        news_article_tickers.entity_distinctiveness,
                        excluded.entity_distinctiveness
                    )
                """,
                (
                    digest,
                    str(ticker).strip().upper(),
                    matched_alias,
                    query_class,
                    max(0.0, min(float(credibility), 1.0)),
                    max(0.0, min(float(salience), 1.0)),
                    int(bool(is_english)),
                    int(bool(is_substantive)),
                    int(bool(contains_financial_keywords)),
                    entity_distinctiveness,
                ),
            )
        return digest, existing is None

    def read_articles(
        self,
        ticker: str,
        *,
        start: datetime,
        end: datetime,
        known_by: datetime | None = None,
    ) -> list[NewsArticle]:
        start_utc = ensure_utc(start)
        end_utc = ensure_utc(end)
        cutoff = ensure_utc(known_by or utc_now())
        if start_utc > end_utc:
            raise ValueError("start must not be after end")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT a.*, t.ticker, t.matched_alias, t.first_query_class,
                       t.credibility, t.salience, t.is_english, t.is_substantive,
                       t.contains_financial_keywords, t.entity_distinctiveness
                FROM news_articles a
                JOIN news_article_tickers t ON t.url_hash = a.url_hash
                WHERE t.ticker = ?
                  AND a.published_at >= ? AND a.published_at <= ?
                  AND a.first_seen_at <= ?
                ORDER BY a.published_at DESC, a.url_hash
                """,
                (
                    str(ticker).strip().upper(),
                    iso_utc(start_utc),
                    iso_utc(end_utc),
                    iso_utc(cutoff),
                ),
            ).fetchall()
        records: list[NewsArticle] = []
        for row in rows:
            try:
                highlights = tuple(json.loads(row["highlights_json"]))
            except (TypeError, ValueError):
                highlights = ()
            try:
                provider_metadata = json.loads(row["provider_metadata_json"]) or {}
                if not isinstance(provider_metadata, dict):
                    provider_metadata = {}
            except (TypeError, ValueError, KeyError):
                provider_metadata = {}
            records.append(
                NewsArticle(
                    url_hash=row["url_hash"],
                    canonical_url=row["canonical_url"],
                    domain=row["domain"],
                    title=row["title"],
                    body=row["body"],
                    highlights=highlights,
                    published_at=parse_utc(row["published_at"]),
                    first_seen_at=parse_utc(row["first_seen_at"]),
                    last_seen_at=parse_utc(row["last_seen_at"]),
                    provider_name=row["provider_name"],
                    provider_id=row["provider_id"],
                    ticker=row["ticker"],
                    matched_alias=row["matched_alias"],
                    first_query_class=row["first_query_class"],
                    credibility=float(row["credibility"]),
                    salience=float(row["salience"]),
                    is_english=bool(row["is_english"]),
                    is_substantive=bool(row["is_substantive"]),
                    contains_financial_keywords=bool(row["contains_financial_keywords"]),
                    entity_distinctiveness=row["entity_distinctiveness"],
                    provider_metadata=provider_metadata,
                )
            )
        return records

    def record_checkpoint(
        self,
        *,
        ticker: str,
        query_class: str,
        query_version: str,
        window_start: datetime,
        window_end: datetime,
        attempted_at: datetime,
        success: bool,
        error: str = "",
    ) -> None:
        attempt = ensure_utc(attempted_at)
        next_day = (attempt.date() + timedelta(days=1)).isoformat() if success else None
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO news_query_checkpoints (
                    ticker, query_class, query_version, window_start, window_end,
                    last_attempt_at, last_success_at, next_eligible_utc_day, status, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(ticker).strip().upper(),
                    query_class,
                    query_version,
                    iso_utc(window_start),
                    iso_utc(window_end),
                    iso_utc(attempt),
                    iso_utc(attempt) if success else None,
                    next_day,
                    "success" if success else "error",
                    " ".join(str(error or "").split())[:500],
                ),
            )

    def next_query_window(
        self,
        *,
        ticker: str,
        query_class: str,
        query_version: str,
        requested_start: datetime,
        requested_end: datetime,
        now: datetime,
    ) -> tuple[datetime, datetime] | None:
        """Return an uncovered interval, applying daily cadence and 24h overlap."""

        start = ensure_utc(requested_start)
        end = ensure_utc(requested_end)
        current = ensure_utc(now)
        day_prefix = current.date().isoformat()
        params = (str(ticker).strip().upper(), query_class, query_version)
        with self._connect() as connection:
            today_rows = connection.execute(
                """
                SELECT window_start, window_end FROM news_query_checkpoints
                WHERE ticker = ? AND query_class = ? AND query_version = ?
                  AND status = 'success' AND substr(last_success_at, 1, 10) = ?
                ORDER BY window_start
                """,
                (*params, day_prefix),
            ).fetchall()
            last_row = connection.execute(
                """
                SELECT window_start, window_end FROM news_query_checkpoints
                WHERE ticker = ? AND query_class = ? AND query_version = ?
                  AND status = 'success'
                ORDER BY last_success_at DESC LIMIT 1
                """,
                params,
            ).fetchone()

        if today_rows:
            earliest = min(parse_utc(row["window_start"]) for row in today_rows)
            latest = max(parse_utc(row["window_end"]) for row in today_rows)
            if earliest <= start and latest >= end:
                return None
            # Same-day wider ingestion retry is core-only and fetches only the gap.
            if query_class == "core" and start < earliest:
                gap_end = min(end, earliest - timedelta(microseconds=1))
                return (start, gap_end) if start <= gap_end else None
            return None

        if last_row is not None:
            prior_end = parse_utc(last_row["window_end"])
            start = max(start, prior_end - timedelta(hours=24))
        return (start, end) if start <= end else None

    def record_fetch(
        self,
        *,
        attempted_at: datetime,
        ticker: str,
        query_class: str,
        query_version: str,
        window_start: datetime,
        window_end: datetime,
        request_id: str = "",
        returned_count: int = 0,
        accepted_count: int = 0,
        new_count: int = 0,
        discard_reasons: Mapping[str, int] | None = None,
        cost_usd: float | None = None,
        cache_hit: bool = False,
        duration_ms: float = 0.0,
        status: str = "success",
        error: str = "",
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO news_fetch_log (
                    attempted_at, ticker, query_class, query_version, window_start,
                    window_end, request_id, returned_count, accepted_count, new_count,
                    discard_reasons_json, cost_usd, cache_hit, duration_ms, status, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    iso_utc(attempted_at),
                    str(ticker).strip().upper(),
                    query_class,
                    query_version,
                    iso_utc(window_start),
                    iso_utc(window_end),
                    request_id,
                    int(returned_count),
                    int(accepted_count),
                    int(new_count),
                    json.dumps(discard_reasons or {}, sort_keys=True),
                    cost_usd,
                    int(bool(cache_hit)),
                    max(0.0, float(duration_ms)),
                    status,
                    " ".join(str(error or "").split())[:500],
                ),
            )

    def fetch_kpis(self, *, ticker: str | None = None, utc_day: date | None = None) -> dict[str, Any]:
        clauses = ["status = 'success'"]
        parameters: list[Any] = []
        if ticker:
            clauses.append("ticker = ?")
            parameters.append(str(ticker).strip().upper())
        if utc_day:
            clauses.append("substr(attempted_at, 1, 10) = ?")
            parameters.append(utc_day.isoformat())
        where = " AND ".join(clauses)
        with self._connect() as connection:
            row = connection.execute(
                f"""
                SELECT COUNT(*) AS fetch_count,
                       SUM(CASE WHEN cache_hit = 0 THEN 1 ELSE 0 END) AS remote_calls,
                       COALESCE(SUM(returned_count), 0) AS returned_count,
                       COALESCE(SUM(accepted_count), 0) AS accepted_count,
                       COALESCE(SUM(new_count), 0) AS new_count,
                       COALESCE(SUM(cost_usd), 0) AS cost_usd
                FROM news_fetch_log WHERE {where}
                """,
                parameters,
            ).fetchone()
            discard_rows = connection.execute(
                f"SELECT discard_reasons_json FROM news_fetch_log WHERE {where}",
                parameters,
            ).fetchall()
        discards: dict[str, int] = {}
        for item in discard_rows:
            try:
                payload = json.loads(item["discard_reasons_json"])
            except (TypeError, ValueError):
                continue
            for reason, count in payload.items():
                discards[str(reason)] = discards.get(str(reason), 0) + int(count)
        returned = int(row["returned_count"] or 0)
        accepted = int(row["accepted_count"] or 0)
        new = int(row["new_count"] or 0)
        entity_discards = sum(
            count for reason, count in discards.items() if reason.startswith("entity_")
        )
        cost = float(row["cost_usd"] or 0.0)
        return {
            "fetch_count": int(row["fetch_count"] or 0),
            "remote_call_count": int(row["remote_calls"] or 0),
            "returned_count": returned,
            "accepted_count": accepted,
            "new_count": new,
            "discard_reasons": dict(sorted(discards.items())),
            "acceptance_rate": None if returned == 0 else accepted / returned,
            "entity_discard_rate": None if returned == 0 else entity_discards / returned,
            "duplicate_rate": None if accepted == 0 else (accepted - new) / accepted,
            "cost_usd": cost,
            "cost_per_accepted_signal": None if accepted == 0 else cost / accepted,
        }

    def coverage_status(self, *, utc_day: date | None = None) -> dict[str, Any]:
        day = (utc_day or utc_now().date()).isoformat()
        with self._connect() as connection:
            successful = connection.execute(
                """
                SELECT COUNT(*) AS count FROM news_query_checkpoints
                WHERE status = 'success' AND substr(last_success_at, 1, 10) = ?
                """,
                (day,),
            ).fetchone()["count"]
            errors = connection.execute(
                """
                SELECT COUNT(*) AS count FROM news_query_checkpoints
                WHERE status = 'error' AND substr(last_attempt_at, 1, 10) = ?
                """,
                (day,),
            ).fetchone()["count"]
            articles = connection.execute("SELECT COUNT(*) AS count FROM news_articles").fetchone()["count"]
            mappings = connection.execute("SELECT COUNT(*) AS count FROM news_article_tickers").fetchone()["count"]
        return {
            "utc_day": day,
            "successful_checkpoints": int(successful),
            "failed_checkpoints": int(errors),
            "article_count": int(articles),
            "article_ticker_count": int(mappings),
        }


class NewsBudgetLedger:
    """Cross-process atomic EXA reservation and cost reconciliation."""

    def __init__(
        self,
        path: str | Path = DEFAULT_NEWS_DB_PATH,
        *,
        daily_budget_usd: Any = None,
        reservation_usd: float = DEFAULT_RESERVATION_USD,
    ) -> None:
        self.path = str(Path(path).expanduser().resolve())
        self.daily_budget_usd, self.configuration_error = configured_daily_budget(daily_budget_usd)
        self.reservation_usd = float(reservation_usd)
        if not math.isfinite(self.reservation_usd) or self.reservation_usd <= 0:
            raise ValueError("reservation_usd must be finite and positive")
        # This also makes initialization idempotent when the ledger is used alone.
        NewsStore(self.path)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    def reserve(
        self,
        *,
        ticker: str,
        query_class: str,
        now: datetime | None = None,
    ) -> BudgetReservation | None:
        if self.daily_budget_usd is None:
            return None
        current = ensure_utc(now or utc_now())
        utc_day = current.date().isoformat()
        reservation_id = uuid.uuid4().hex
        with self._connect() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                spent = float(
                    connection.execute(
                        "SELECT COALESCE(SUM(charged_usd), 0) AS total FROM news_budget_ledger WHERE utc_day = ?",
                        (utc_day,),
                    ).fetchone()["total"]
                )
                if spent + self.reservation_usd > self.daily_budget_usd + 1e-12:
                    connection.execute("ROLLBACK")
                    return None
                connection.execute(
                    """
                    INSERT INTO news_budget_ledger (
                        reservation_id, utc_day, ticker, query_class, reserved_usd,
                        charged_usd, settled_cost_usd, status, created_at, settled_at, warning
                    ) VALUES (?, ?, ?, ?, ?, ?, NULL, 'reserved', ?, NULL, '')
                    """,
                    (
                        reservation_id,
                        utc_day,
                        str(ticker).strip().upper(),
                        query_class,
                        self.reservation_usd,
                        self.reservation_usd,
                        iso_utc(current),
                    ),
                )
                connection.execute("COMMIT")
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return BudgetReservation(reservation_id, utc_day, self.reservation_usd)

    def settle(
        self,
        reservation: BudgetReservation,
        cost_usd: Any,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        current = ensure_utc(now or utc_now())
        valid_cost: float | None
        try:
            valid_cost = float(cost_usd)
        except (TypeError, ValueError):
            valid_cost = None
        if valid_cost is not None and (not math.isfinite(valid_cost) or valid_cost < 0):
            valid_cost = None
        pricing_drift = valid_cost is not None and valid_cost > reservation.reserved_usd + 1e-12
        warning = ""
        if valid_cost is None:
            status = "retained_missing_cost"
            charged = reservation.reserved_usd
            warning = "EXA response cost missing or invalid; reservation retained"
        else:
            status = "settled"
            charged = valid_cost
            if pricing_drift:
                warning = "EXA response cost exceeded the pre-call reservation; further calls must stop"
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE news_budget_ledger SET
                    charged_usd=?, settled_cost_usd=?, status=?, settled_at=?, warning=?
                WHERE reservation_id=? AND status='reserved'
                """,
                (
                    charged,
                    valid_cost,
                    status,
                    iso_utc(current),
                    warning,
                    reservation.reservation_id,
                ),
            )
        if cursor.rowcount != 1:
            raise ValueError("budget reservation is missing or already settled")
        return {"cost_usd": valid_cost, "charged_usd": charged, "pricing_drift": pricing_drift, "warning": warning}

    def retain_after_error(
        self,
        reservation: BudgetReservation,
        *,
        error: str,
        now: datetime | None = None,
    ) -> None:
        current = ensure_utc(now or utc_now())
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE news_budget_ledger SET status='retained_error', settled_at=?, warning=?
                WHERE reservation_id=? AND status='reserved'
                """,
                (iso_utc(current), " ".join(str(error).split())[:500], reservation.reservation_id),
            )

    def status(self, *, utc_day: date | None = None, now: datetime | None = None) -> dict[str, Any]:
        current = ensure_utc(now or utc_now())
        day = (utc_day or current.date()).isoformat()
        with self._connect() as connection:
            stale_before = iso_utc(current - timedelta(hours=1))
            connection.execute(
                """
                UPDATE news_budget_ledger
                SET status='retained_stale', settled_at=?,
                    warning='stale reservation retained after one hour'
                WHERE utc_day=? AND status='reserved' AND created_at < ?
                """,
                (iso_utc(current), day, stale_before),
            )
            row = connection.execute(
                """
                SELECT COALESCE(SUM(charged_usd), 0) AS cost,
                       COUNT(*) AS reservations,
                       SUM(CASE WHEN status = 'reserved' THEN 1 ELSE 0 END) AS pending,
                       SUM(CASE WHEN status LIKE 'retained_%' THEN 1 ELSE 0 END) AS retained
                FROM news_budget_ledger WHERE utc_day = ?
                """,
                (day,),
            ).fetchone()
        cost = float(row["cost"] or 0.0)
        budget = self.daily_budget_usd
        return {
            "utc_day": day,
            "budget_usd": budget,
            "cost_usd": cost,
            "remaining_usd": None if budget is None else max(0.0, budget - cost),
            "reservation_count": int(row["reservations"] or 0),
            "pending_reservations": int(row["pending"] or 0),
            "retained_reservations": int(row["retained"] or 0),
            "configuration_error": self.configuration_error,
        }
