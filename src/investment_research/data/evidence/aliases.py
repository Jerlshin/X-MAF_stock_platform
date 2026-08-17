"""Persistent company-name aliases used for EXA queries and entity filtering.

This is a store, not reference data. `CompanyAliasStore` writes to the *same
SQLite file as the news store* — every caller constructs it as
`CompanyAliasStore(news_store.path)` — and `build_default_aliases` fetches the
NSE constituent list over the network. Living under `data/reference/` made that
package the only one there that opened a socket or a database, and inverted the
data plane: a reference module imported an acquisition provider.

`data/reference/` is now pure, bundled, side-effect-free vocabulary, which
`tests/test_architecture_boundaries.py` enforces by treating it as an I/O-free
layer.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from investment_research.contracts.market import (
    market_for_ticker,
    normalize_ticker_for_market,
)
from investment_research.platform.time import utc_now
from investment_research.data.reference.company_names import COMPANY_NAME_OVERRIDES
from investment_research.data.acquisition.india.universe_metadata import (
    load_india_universe_metadata,
)


LEGAL_SUFFIXES = {
    "co",
    "company",
    "corp",
    "corporation",
    "inc",
    "incorporated",
    "limited",
    "ltd",
    "llc",
    "llp",
    "plc",
    "pvt",
    "private",
}
LOW_DISTINCTIVENESS_WORDS = {
    "bank",
    "capital",
    "energy",
    "finance",
    "industries",
    "international",
    "power",
    "steel",
}
_SPACE_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[^a-z0-9]+")


def normalize_entity_text(value: Any) -> str:
    """Normalize names without permitting substring-only entity matches."""

    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(character for character in text if not unicodedata.combining(character))
    text = text.casefold().replace("&", " and ")
    return _SPACE_RE.sub(" ", _NON_WORD_RE.sub(" ", text)).strip()


def strip_legal_suffixes(value: Any) -> str:
    tokens = normalize_entity_text(value).split()
    while tokens and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def normalize_ticker(value: Any, market: str | None = None) -> str:
    """Alias-store key: an upper-cased symbol carrying its exchange suffix.

    Unlike `contracts.market.normalize_ticker_for_market` this refuses an empty
    ticker instead of returning one, because an empty alias key would collide
    every company onto one row. The suffix rule itself is the shared one.
    """

    ticker = str(value or "").strip().upper()
    if not ticker:
        raise ValueError("ticker must not be empty")
    return normalize_ticker_for_market(ticker, market_for_ticker(ticker, market))


def _grade_alias(value: str) -> str:
    tokens = normalize_entity_text(value).split()
    if not tokens:
        return "low"
    if len(tokens) == 1 and (len(tokens[0]) <= 4 or tokens[0] in LOW_DISTINCTIVENESS_WORDS):
        return "low"
    if len(tokens) == 1:
        return "medium"
    return "high"


def _aliases_for_name(canonical_name: str, extras: Iterable[str] = ()) -> tuple[str, ...]:
    candidates = [canonical_name, strip_legal_suffixes(canonical_name), *extras]
    aliases: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        normalized = normalize_entity_text(candidate)
        if normalized and normalized not in seen:
            seen.add(normalized)
            aliases.append(normalized)
    return tuple(aliases)


@dataclass(frozen=True)
class CompanyAlias:
    ticker: str
    market: str
    canonical_name: str
    aliases: tuple[str, ...]
    exa_entity_phrase: str | None
    distinctiveness: str
    provenance: str
    updated_at: datetime

    def __post_init__(self) -> None:
        if self.distinctiveness not in {"high", "medium", "low"}:
            raise ValueError("distinctiveness must be high, medium, or low")


@dataclass(frozen=True)
class EntityMatch:
    matched: bool
    alias: str | None = None
    distinctiveness: str | None = None
    requires_financial_context: bool = False


ALIAS_SCHEMA = """
CREATE TABLE IF NOT EXISTS company_aliases (
    ticker TEXT PRIMARY KEY,
    market TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    aliases_json TEXT NOT NULL,
    exa_entity_phrase TEXT,
    distinctiveness TEXT NOT NULL,
    provenance TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_company_alias_market ON company_aliases (market, ticker);
"""


class CompanyAliasStore:
    """SQLite-backed alias registry; runtime resolution never calls yfinance."""

    def __init__(self, path: str | Path):
        self.path = str(Path(path).expanduser().resolve())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as connection:
            connection.executescript(ALIAS_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _materialize(row: sqlite3.Row) -> CompanyAlias:
        try:
            aliases = tuple(json.loads(row["aliases_json"]))
        except (TypeError, ValueError):
            aliases = ()
        updated = datetime.fromisoformat(str(row["updated_at"]).replace("Z", "+00:00"))
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=timezone.utc)
        return CompanyAlias(
            ticker=row["ticker"],
            market=row["market"],
            canonical_name=row["canonical_name"],
            aliases=aliases,
            exa_entity_phrase=row["exa_entity_phrase"],
            distinctiveness=row["distinctiveness"],
            provenance=row["provenance"],
            updated_at=updated.astimezone(timezone.utc),
        )

    def upsert(self, record: CompanyAlias) -> None:
        ticker = normalize_ticker(record.ticker, record.market)
        aliases = _aliases_for_name(record.canonical_name, record.aliases)
        with self._lock, self._connect() as connection:
            previous = connection.execute(
                "SELECT canonical_name, aliases_json, provenance FROM company_aliases WHERE ticker = ?",
                (ticker,),
            ).fetchone()
            provenance = record.provenance
            if previous is not None:
                try:
                    prior_aliases = tuple(json.loads(previous["aliases_json"]))
                except (TypeError, ValueError):
                    prior_aliases = ()
                aliases = _aliases_for_name(
                    record.canonical_name,
                    (*aliases, previous["canonical_name"], *prior_aliases),
                )
                sources = [item for item in (previous["provenance"], provenance) if item]
                provenance = ";".join(dict.fromkeys(sources))
            connection.execute(
                """
                INSERT INTO company_aliases (
                    ticker, market, canonical_name, aliases_json, exa_entity_phrase,
                    distinctiveness, provenance, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticker) DO UPDATE SET
                    market=excluded.market,
                    canonical_name=excluded.canonical_name,
                    aliases_json=excluded.aliases_json,
                    exa_entity_phrase=excluded.exa_entity_phrase,
                    distinctiveness=excluded.distinctiveness,
                    provenance=excluded.provenance,
                    updated_at=excluded.updated_at
                """,
                (
                    ticker,
                    market_for_ticker(ticker, record.market),
                    " ".join(record.canonical_name.split()),
                    json.dumps(aliases, ensure_ascii=False),
                    " ".join(str(record.exa_entity_phrase or "").split()) or None,
                    record.distinctiveness,
                    provenance,
                    record.updated_at.astimezone(timezone.utc).isoformat(),
                ),
            )

    def upsert_many(self, records: Iterable[CompanyAlias]) -> int:
        count = 0
        for record in records:
            self.upsert(record)
            count += 1
        return count

    def get(self, ticker: str) -> CompanyAlias | None:
        normalized = normalize_ticker(ticker)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM company_aliases WHERE ticker = ?",
                (normalized,),
            ).fetchone()
        return self._materialize(row) if row is not None else None

    def resolve(self, ticker: str, market: str | None = None) -> CompanyAlias:
        normalized = normalize_ticker(ticker, market)
        stored = self.get(normalized)
        if stored is not None:
            return stored

        base = normalized.removesuffix(".NS").removesuffix(".BO")
        try:
            from investment_research.contracts.evidence import TICKER_ALIASES

            static_aliases = tuple(TICKER_ALIASES.get(base, ()))
        except Exception:
            static_aliases = ()
        canonical = static_aliases[0].title() if static_aliases else base
        aliases = _aliases_for_name(canonical, (*static_aliases, base))
        grade = min((_grade_alias(alias) for alias in aliases), default="low", key=("low", "medium", "high").index)
        phrase = canonical if _grade_alias(canonical) == "high" else None
        return CompanyAlias(
            ticker=normalized,
            market=market_for_ticker(normalized, market),
            canonical_name=canonical,
            aliases=aliases,
            exa_entity_phrase=phrase,
            distinctiveness=grade,
            provenance="static_fallback",
            updated_at=utc_now(),
        )

    def ambiguous_aliases(self, record: CompanyAlias) -> set[str]:
        if not record.aliases:
            return set()
        owners: dict[str, int] = {alias: 0 for alias in record.aliases}
        with self._connect() as connection:
            rows = connection.execute("SELECT aliases_json FROM company_aliases").fetchall()
        for row in rows:
            try:
                aliases = set(json.loads(row["aliases_json"]))
            except (TypeError, ValueError):
                continue
            for alias in owners:
                if alias in aliases:
                    owners[alias] += 1
        return {alias for alias, count in owners.items() if count > 1}

    def match_entity(
        self,
        record: CompanyAlias,
        text: str,
        *,
        contains_financial_keywords: bool,
    ) -> EntityMatch:
        normalized_text = f" {normalize_entity_text(text)} "
        ambiguous = self.ambiguous_aliases(record)
        base_symbol = record.ticker.removesuffix(".NS").removesuffix(".BO").casefold()
        candidates = list(dict.fromkeys((*record.aliases, base_symbol)))
        candidates.sort(key=lambda item: (len(item.split()), len(item)), reverse=True)
        for alias in candidates:
            normalized_alias = normalize_entity_text(alias)
            if not normalized_alias or f" {normalized_alias} " not in normalized_text:
                continue
            grade = _grade_alias(normalized_alias)
            if normalized_alias in ambiguous or normalized_alias == base_symbol and len(base_symbol) <= 4:
                grade = "low"
            if record.distinctiveness == "low":
                grade = "low"
            requires_context = grade == "low"
            if requires_context and not contains_financial_keywords:
                continue
            return EntityMatch(True, normalized_alias, grade, requires_context)
        return EntityMatch(False)

    def statistics(self) -> dict[str, Any]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT market, COUNT(*) AS count FROM company_aliases GROUP BY market"
            ).fetchall()
            total = connection.execute("SELECT COUNT(*) AS count FROM company_aliases").fetchone()["count"]
            missing = connection.execute(
                "SELECT COUNT(*) AS count FROM company_aliases WHERE TRIM(canonical_name) = ''"
            ).fetchone()["count"]
        return {
            "total": int(total),
            "by_market": {row["market"]: int(row["count"]) for row in rows},
            "canonical_name_coverage": None if not total else round((total - missing) / total, 6),
        }


def make_alias(
    ticker: str,
    market: str,
    canonical_name: str,
    *,
    aliases: Iterable[str] = (),
    entity_phrase: str | None = None,
    distinctiveness: str | None = None,
    provenance: str,
    updated_at: datetime | None = None,
) -> CompanyAlias:
    clean_name = " ".join(str(canonical_name or "").split())
    if not clean_name:
        raise ValueError(f"canonical_name is missing for {ticker}")
    derived_aliases = _aliases_for_name(clean_name, aliases)
    grade = distinctiveness or max(
        (_grade_alias(alias) for alias in derived_aliases),
        default="low",
        key=("low", "medium", "high").index,
    )
    default_phrase = strip_legal_suffixes(clean_name) or clean_name
    phrase = " ".join(str(entity_phrase or default_phrase).split())
    if len(phrase.split()) > 5 or _grade_alias(phrase) != "high":
        phrase = ""
    return CompanyAlias(
        ticker=normalize_ticker(ticker, market),
        market=market_for_ticker(ticker, market),
        canonical_name=clean_name,
        aliases=derived_aliases,
        exa_entity_phrase=phrase or None,
        distinctiveness=grade,
        provenance=provenance,
        updated_at=updated_at or utc_now(),
    )


def aliases_from_nse_metadata(metadata: Mapping[str, Mapping[str, Any]]) -> list[CompanyAlias]:
    records: list[CompanyAlias] = []
    for ticker, values in metadata.items():
        name = str(values.get("company_name") or "").strip()
        if not name:
            continue
        records.append(
            make_alias(ticker, "INDIA", name, provenance="NSE:NIFTY500")
        )
    return records


def aliases_from_us_overrides(overrides: Mapping[str, str] | None = None) -> list[CompanyAlias]:
    if overrides is None:
        overrides = COMPANY_NAME_OVERRIDES
    return [
        make_alias(ticker, "US", name, provenance="project:COMPANY_NAME_OVERRIDES")
        for ticker, name in overrides.items()
        if str(name or "").strip()
    ]


def aliases_from_operator_csv(path: str | Path) -> list[CompanyAlias]:
    records: list[CompanyAlias] = []
    with Path(path).expanduser().open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"ticker", "market", "canonical_name"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise ValueError("operator alias CSV requires ticker, market, and canonical_name columns")
        for row_number, row in enumerate(reader, start=2):
            raw_aliases = str(row.get("aliases") or "")
            aliases = [item.strip() for item in re.split(r"[|;]", raw_aliases) if item.strip()]
            try:
                records.append(
                    make_alias(
                        row.get("ticker", ""),
                        row.get("market", ""),
                        row.get("canonical_name", ""),
                        aliases=aliases,
                        entity_phrase=row.get("exa_entity_phrase") or None,
                        distinctiveness=row.get("distinctiveness") or None,
                        provenance=f"operator:{Path(path).name}",
                    )
                )
            except ValueError as exc:
                raise ValueError(f"operator alias CSV row {row_number}: {exc}") from exc
    return records


def build_default_aliases(
    store: CompanyAliasStore,
    *,
    india_universe_csv: str | None = None,
    operator_csv: str | Path | None = None,
    target_size: int = 500,
) -> dict[str, Any]:
    """Build aliases from the official NSE loader and project US overrides."""

    _, metadata = load_india_universe_metadata(
        universe_csv=india_universe_csv,
        target_size=target_size,
    )
    nse_records = aliases_from_nse_metadata(metadata)
    us_records = aliases_from_us_overrides()
    operator_records = aliases_from_operator_csv(operator_csv) if operator_csv else []
    store.upsert_many((*nse_records, *us_records, *operator_records))
    return {
        "nse": len(nse_records),
        "us": len(us_records),
        "operator": len(operator_records),
        **store.statistics(),
    }
