"""Parse IndianAPI symbol-directory payloads into ``SymbolRecord`` values.

Two provider surfaces can seed the symbol master:

``/industry_search``
    Verified against the published OpenAPI description. Returns ``id``,
    ``commonName``, ``mgIndustry``, ``mgSector``, ``exchangeCodeBse``,
    ``exchangeCodeNsi``, ``bseRic`` and ``nseRic``. This is the richest source
    and the only one that supplies ``indian_api_id`` plus a sector taxonomy.

``/static/all_stocks.json``
    Referenced by the ingestion plan but its exact shape is not yet confirmed
    against a live response. The reader below therefore accepts the plausible
    encodings (list of objects, ``{"data": [...]}``, or a symbol → object map)
    and records a warning rather than failing when a field is absent.

Both paths converge on the same normalization so downstream code never learns
which surface a symbol came from.

Alias policy: aliases exist so news retrieval can match "Tata Motors" as well as
``TATAMOTORS``. They are derived only from names the provider actually returned —
never invented — because a wrong alias silently attributes another company's news.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from investment_research.data.store.records import SymbolRecord


PARSER_VERSION = "india.symbols.v1"

#: Legal-form suffixes stripped to produce a searchable alias.
_CORPORATE_SUFFIXES = (
    "limited", "ltd", "ltd.", "private", "pvt", "pvt.", "corporation", "corp",
    "company", "co", "co.", "incorporated", "inc", "inc.", "plc",
)

_TICKER_SUFFIX_RE = re.compile(r"\.(NS|BO|NSE|BSE)$", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")


def _text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.lower() in {"none", "null", "nan", "-"} else text


def _symbol_text(value: Any) -> str:
    return _TICKER_SUFFIX_RE.sub("", _text(value)).strip().upper()


def _strip_corporate_suffix(name: str) -> str:
    words = _WHITESPACE_RE.sub(" ", name).strip().split(" ")
    while words and words[-1].strip(".,").lower() in _CORPORATE_SUFFIXES:
        words.pop()
    return " ".join(words).strip()


def build_aliases(*names: str) -> tuple[str, ...]:
    """Derive search aliases from provider-supplied names only."""

    aliases: list[str] = []
    for name in names:
        cleaned = _WHITESPACE_RE.sub(" ", _text(name))
        if not cleaned:
            continue
        aliases.append(cleaned)
        shortened = _strip_corporate_suffix(cleaned)
        # A single remaining word is usually too generic to be a safe news alias
        # ("Tata", "Bajaj"), so require at least two.
        if shortened and shortened != cleaned and len(shortened.split(" ")) >= 2:
            aliases.append(shortened)
    seen: set[str] = set()
    unique: list[str] = []
    for alias in aliases:
        key = alias.upper()
        if key not in seen:
            seen.add(key)
            unique.append(alias)
    return tuple(unique)


@dataclass(frozen=True)
class SymbolParseResult:
    records: tuple[SymbolRecord, ...]
    warnings: tuple[str, ...]
    skipped: int = 0
    #: Entries that are real listings but carry no NSE code. Both surfaces
    #: include BSE-only companies; excluding them is correct for an NSE store
    #: and is not a parse failure, so they are counted rather than warned about.
    bse_only: int = 0


def _iter_entries(payload: Any) -> Iterable[Mapping[str, Any]]:
    """Yield mappings from the shapes these endpoints are known to return."""

    if payload is None:
        return
    if isinstance(payload, Mapping):
        for key in ("data", "results", "stocks", "symbols", "items"):
            nested = payload.get(key)
            if isinstance(nested, (list, tuple)):
                yield from (item for item in nested if isinstance(item, Mapping))
                return
        # A symbol -> details map, e.g. {"TCS": {...}}.
        for key, value in payload.items():
            if isinstance(value, Mapping):
                merged = dict(value)
                merged.setdefault("symbol", key)
                yield merged
        return
    if isinstance(payload, (list, tuple)):
        for item in payload:
            if isinstance(item, Mapping):
                yield item
            elif isinstance(item, str) and item.strip():
                yield {"symbol": item}


def _first(entry: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = _text(entry.get(key))
        if value:
            return value
    return ""


def parse_symbol_directory(payload: Any, *, source_endpoint: str) -> SymbolParseResult:
    """Normalize an IndianAPI symbol-directory payload.

    An entry without a resolvable NSE symbol is skipped with a warning rather
    than guessed at; a wrong canonical symbol would corrupt every join that
    depends on it.
    """

    records: list[SymbolRecord] = []
    warnings: list[str] = []
    seen: set[str] = set()
    skipped = 0
    bse_only = 0

    for index, entry in enumerate(_iter_entries(payload)):
        # ``/static/all_stocks.json`` uses hyphenated keys (``nse-code``,
        # ``bse-code``); ``/industry_search`` uses camelCase. Both are matched
        # here so neither surface needs its own reader.
        nse_symbol = _symbol_text(
            _first(
                entry,
                "exchangeCodeNsi", "nse-code", "nseCode", "nseSymbol", "nse_symbol",
                "symbol", "tickerId", "ticker",
            )
        )
        if not nse_symbol:
            nse_symbol = _symbol_text(_first(entry, "nseRic"))
        if not nse_symbol:
            # A listing with a BSE code but no NSE code is a BSE-only company,
            # not a malformed entry. Out of scope for an NSE store, so counted
            # quietly instead of filling the warning budget.
            if _first(entry, "exchangeCodeBse", "bse-code", "bseCode", "bse_code", "bseRic"):
                bse_only += 1
                continue
            skipped += 1
            if len(warnings) < 20:
                warnings.append(f"{source_endpoint}[{index}]: no resolvable NSE symbol; entry skipped")
            continue
        if nse_symbol in seen:
            continue
        seen.add(nse_symbol)

        common_name = _first(entry, "commonName", "common_name", "companyName", "company_name", "name")
        company_name = _first(entry, "companyName", "company_name", "commonName", "name")
        bse_code = _first(entry, "exchangeCodeBse", "bse-code", "bseCode", "bse_code")
        isin = _first(entry, "isin", "ISIN").upper() or None
        provider_id = _first(entry, "id", "stockId", "stock_id", "tickerId")

        records.append(
            SymbolRecord(
                symbol=nse_symbol,
                nse_symbol=nse_symbol,
                exchange="NSE",
                bse_code=bse_code or None,
                isin=isin,
                indian_api_id=provider_id or None,
                company_name=company_name or None,
                aliases=build_aliases(common_name, company_name),
                sector=_first(entry, "mgSector", "sector") or None,
                industry=_first(entry, "mgIndustry", "industry") or None,
            )
        )

    if not records and payload is not None:
        detail = f" ({bse_only} BSE-only entries excluded)" if bse_only else ""
        warnings.append(f"{source_endpoint}: payload contained no usable symbol entries{detail}")
    elif bse_only:
        warnings.append(f"{source_endpoint}: excluded {bse_only} BSE-only listings")

    return SymbolParseResult(
        records=tuple(records),
        warnings=tuple(warnings),
        skipped=skipped,
        bse_only=bse_only,
    )


def parse_industry_search(payload: Any) -> SymbolParseResult:
    return parse_symbol_directory(payload, source_endpoint="industry_search")


def parse_all_stocks(payload: Any) -> SymbolParseResult:
    return parse_symbol_directory(payload, source_endpoint="static/all_stocks.json")


def merge_symbol_records(
    existing: SymbolRecord | None,
    incoming: SymbolRecord,
) -> SymbolRecord:
    """Enrich ``existing`` with ``incoming`` using field-dependent precedence.

    Section 7.4 forbids any source from erasing a populated field it does not
    carry, but "who wins when both have a value" differs by field:

    * **Exchange-filed identity** (``isin``) — the local value came from the NSE
      bhavcopy, which is the filing source. It is kept even when the provider
      disagrees, matching "official filing > aggregator".
    * **Provider-described attributes** (``indian_api_id``, ``company_name``,
      ``sector``, ``industry``, ``bse_code``) — IndianAPI is the describing
      authority and a refreshed value should land, so a sector reclassification
      is picked up rather than frozen at first sight.
    * **Aliases** — unioned, never replaced, because each source contributes
      different search surface.
    """

    incoming = incoming.normalized()
    if existing is None:
        return incoming
    existing = existing.normalized()

    def keep_local(current: Any, candidate: Any) -> Any:
        """Existing wins; incoming only fills a gap."""

        return current if current not in (None, "") else candidate

    def prefer_provider(current: Any, candidate: Any) -> Any:
        """Incoming wins when it has a value; never blanks an existing one."""

        return candidate if candidate not in (None, "") else current

    return SymbolRecord(
        symbol=existing.symbol,
        nse_symbol=existing.nse_symbol or incoming.nse_symbol,
        exchange=existing.exchange or incoming.exchange,
        bse_code=prefer_provider(existing.bse_code, incoming.bse_code),
        isin=keep_local(existing.isin, incoming.isin),
        indian_api_id=prefer_provider(existing.indian_api_id, incoming.indian_api_id),
        company_name=prefer_provider(existing.company_name, incoming.company_name),
        aliases=tuple(sorted({*existing.aliases, *incoming.aliases})),
        sector=prefer_provider(existing.sector, incoming.sector),
        industry=prefer_provider(existing.industry, incoming.industry),
        active_from=existing.active_from or incoming.active_from,
        active_to=existing.active_to or incoming.active_to,
        is_active=existing.is_active,
    ).normalized()


def unresolved_symbols(
    known: Sequence[str],
    parsed: Sequence[SymbolRecord],
) -> tuple[str, ...]:
    """Known symbols the provider directory did not describe."""

    described = {record.nse_symbol.upper() for record in parsed}
    return tuple(sorted({value.strip().upper() for value in known} - described))


__all__ = [
    "PARSER_VERSION",
    "SymbolParseResult",
    "build_aliases",
    "merge_symbol_records",
    "parse_all_stocks",
    "parse_industry_search",
    "parse_symbol_directory",
    "unresolved_symbols",
]
