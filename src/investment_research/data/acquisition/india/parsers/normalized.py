"""Pure defensive parsers for IndianAPI's normalized ingestion records."""

from __future__ import annotations

import calendar
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

from investment_research.data.store.base import ensure_utc, utc_now
from investment_research.data.store.records import (
    AnalystRecord,
    CompanySnapshotRecord,
    EvidenceRecord,
    FinancialPeriodRecord,
    HistoricalSeriesRecord,
    IndexLevelRecord,
    LiveQuoteRecord,
    MarketMoverRecord,
    ShareholdingRecord,
)


PARSER_VERSION = "indianapi-v1"
_KEY = re.compile(r"[^a-z0-9]+")
IST = ZoneInfo("Asia/Kolkata")

_INDEX_CODE_ALIASES = {
    "nifty": "NIFTY 50",
    "nifty50": "NIFTY 50",
    "niftyfifty": "NIFTY 50",
    "indiavix": "INDIA VIX",
}


@dataclass(frozen=True)
class ParseResult:
    records: tuple[Any, ...] = ()
    warnings: tuple[str, ...] = ()
    skipped: int = 0


@dataclass(frozen=True)
class CompanyBundle:
    snapshots: tuple[CompanySnapshotRecord, ...] = ()
    financial_periods: tuple[FinancialPeriodRecord, ...] = ()
    shareholding: tuple[ShareholdingRecord, ...] = ()
    evidence: tuple[EvidenceRecord, ...] = ()
    analyst: tuple[AnalystRecord, ...] = ()
    warnings: tuple[str, ...] = ()


def _norm(value: object) -> str:
    return _KEY.sub("", str(value or "").strip().lower())


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _data(payload: Any) -> Any:
    if isinstance(payload, Mapping):
        for key in ("data", "result", "results", "response"):
            if key in payload and payload[key] is not None:
                return payload[key]
    return payload


def _first(mapping: Mapping[str, Any], *aliases: str) -> Any:
    indexed = {_norm(key): value for key, value in mapping.items()}
    for alias in aliases:
        value = indexed.get(_norm(alias))
        if value not in (None, "", "NA", "N/A", "null", "-"):
            return value
    return None


def _number(value: Any) -> float | None:
    if value in (None, "", "NA", "N/A", "null", "-"):
        return None
    try:
        cleaned = str(value).replace(",", "").replace("%", "").strip()
        parsed = float(cleaned)
        return parsed if parsed == parsed and parsed not in {float("inf"), float("-inf")} else None
    except (TypeError, ValueError):
        return None


def _integer(value: Any) -> int | None:
    parsed = _number(value)
    return int(parsed) if parsed is not None else None


def _datetime(value: Any, *, fallback: datetime | None = None) -> datetime:
    if isinstance(value, datetime):
        return ensure_utc(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        seconds = float(value) / 1000 if float(value) > 1e12 else float(value)
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    text = str(value or "").strip()
    if text:
        try:
            return ensure_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y", "%d %b %Y", "%d %B %Y", "%d %b %Y %H:%M:%S"):
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return ensure_utc(fallback or utc_now())


def _index_timestamp(row: Mapping[str, Any], fetched_at: datetime) -> datetime:
    """Parse IndianAPI's separate IST date/time fields into a UTC instant."""

    direct = _first(row, "timestamp", "lastUpdateTime", "observedAt")
    if direct is not None:
        return _datetime(direct, fallback=fetched_at)
    raw_date = _first(row, "date", "indexDate")
    raw_time = _first(row, "time", "lastUpdateTime")
    if raw_date is None:
        return ensure_utc(fetched_at)
    text = f"{raw_date} {raw_time or '00:00:00'}"
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d-%m-%Y %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=IST).astimezone(timezone.utc)
        except ValueError:
            continue
    return _datetime(raw_date, fallback=fetched_at)


def _canonical_index_code(value: Any) -> str:
    text = " ".join(str(value or "").strip().upper().replace("_", " ").split())
    return _INDEX_CODE_ALIASES.get(_norm(text), text)


def _date(value: Any, *, fallback: date | None = None) -> date:
    return _datetime(value, fallback=datetime.combine(fallback or utc_now().date(), datetime.min.time(), tzinfo=timezone.utc)).date()


_ANALYST_AGE_DAYS = {
    "current": 0,
    "today": 0,
    "oneweekago": 7,
    "sevendaysago": 7,
    "thirtydaysago": 30,
    "sixtydaysago": 60,
    "ninetydaysago": 90,
}


def _analyst_snapshot_date(row: Mapping[str, Any], fetched_at: datetime) -> date:
    """Resolve dated or provider-relative analyst snapshots without collapsing ages."""

    direct = _first(row, "date", "snapshotDate", "asOf")
    if direct is not None:
        return _date(direct, fallback=fetched_at.date())
    age = str(_first(row, "age") or "").strip()
    normalized_age = _norm(age)
    days = _ANALYST_AGE_DAYS.get(normalized_age)
    if days is None:
        match = re.fullmatch(r"(\d+)daysago", normalized_age)
        days = int(match.group(1)) if match else 0
    return fetched_at.date() - timedelta(days=days)


def _period_date(value: object) -> date | None:
    text = str(value or "").strip()
    if not text or text.upper() == "TTM":
        return None
    for fmt in ("%b %Y", "%B %Y", "%Y-%m-%d", "%d %b %Y"):
        try:
            parsed = datetime.strptime(text, fmt)
            return date(parsed.year, parsed.month, calendar.monthrange(parsed.year, parsed.month)[1])
        except ValueError:
            continue
    return None


def _rows(payload: Any) -> list[Mapping[str, Any]]:
    value = _data(payload)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [item for item in value if isinstance(item, Mapping)]
    if isinstance(value, Mapping):
        for key in ("stocks", "items", "values", "records", "news", "announcements"):
            nested = value.get(key)
            if isinstance(nested, Sequence) and not isinstance(nested, (str, bytes, bytearray)):
                return [item for item in nested if isinstance(item, Mapping)]
        # Batch quote payloads sometimes key each quote by symbol.
        if value and all(isinstance(item, Mapping) for item in value.values()):
            return [{"_envelope_symbol": key, **dict(item)} for key, item in value.items()]
        return [value]
    return []


def _collection_rows(payload: Any) -> list[Mapping[str, Any]]:
    """Find the nearest record collection inside defensive provider envelopes."""

    value = _data(payload)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [item for item in value if isinstance(item, Mapping)]
    if not isinstance(value, Mapping):
        return []
    for nested in value.values():
        if isinstance(nested, Sequence) and not isinstance(nested, (str, bytes, bytearray)):
            records = [item for item in nested if isinstance(item, Mapping)]
            if records:
                return records
    record_anchors = {
        "id", "symbol", "nsecode", "title", "headline", "date", "publishedat",
        "announcementdate", "calldate", "ratingdate", "indexname", "name", "value",
    }
    if {_norm(key) for key in value} & record_anchors:
        return [value]
    for nested in value.values():
        if isinstance(nested, Mapping):
            records = _collection_rows(nested)
            if records:
                return records
    return [value]


def _stable_id(*parts: Any) -> str:
    encoded = "|".join(json.dumps(part, sort_keys=True, default=str) for part in parts)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _provenance(fetched_at: datetime, raw_payload_id: str | None, source_record_id: Any = None) -> dict[str, Any]:
    moment = ensure_utc(fetched_at)
    return {
        "source": "indianapi", "source_record_id": str(source_record_id) if source_record_id is not None else None,
        "fetched_at": moment, "available_at": moment, "raw_payload_id": raw_payload_id,
        "parser_version": PARSER_VERSION,
    }


def parse_live_quotes(payload: Any, *, fetched_at: datetime, raw_payload_id: str | None = None) -> ParseResult:
    records: list[LiveQuoteRecord] = []
    warnings: list[str] = []
    skipped = 0
    for index, row in enumerate(_rows(payload)):
        symbol = _first(row, "symbol", "nseCode", "nse-code", "exchangeCodeNse", "exchangeCodeNsi", "ticker", "stock_name") or row.get("_envelope_symbol")
        if not symbol:
            skipped += 1
            if len(warnings) < 20: warnings.append(f"quote[{index}]: missing symbol")
            continue
        source_time_raw = _first(row, "timestamp", "lastUpdateTime", "lastTradeTime", "dateTime", "datetime")
        source_time = _datetime(source_time_raw, fallback=fetched_at) if source_time_raw else None
        records.append(LiveQuoteRecord(
            symbol=str(symbol), observed_at=source_time or fetched_at, source_timestamp=source_time,
            open=_number(_first(row, "open", "openPrice", "dayOpen")),
            high=_number(_first(row, "high", "dayHigh", "highPrice")),
            low=_number(_first(row, "low", "dayLow", "lowPrice")),
            provider_close=_number(_first(row, "close", "previousClose", "prevClose")),
            ltp=_number(_first(row, "ltp", "lastPrice", "currentPrice", "price")),
            change=_number(_first(row, "change", "netChange")),
            change_percent=_number(_first(row, "percentChange", "changePercent", "pChange")),
            volume=_number(_first(row, "volume", "totalTradedVolume", "tradedVolume")),
            depth=dict(_mapping(_first(row, "depth", "marketDepth", "bidAsk"))),
            **_provenance(fetched_at, raw_payload_id, _first(row, "id", "tickerId") or index),
        ))
    return ParseResult(tuple(records), tuple(warnings), skipped)


def _deep_value(value: Any, aliases: set[str]) -> Any:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if _norm(key) in aliases and item not in (None, "", "NA", "N/A"):
                return item
        for item in value.values():
            found = _deep_value(item, aliases)
            if found not in (None, "", "NA", "N/A"): return found
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for item in value:
            found = _deep_value(item, aliases)
            if found not in (None, "", "NA", "N/A"): return found
    return None


def _metric(payload: Any, *aliases: str) -> float | None:
    return _number(_deep_value(payload, {_norm(alias) for alias in aliases}))


def _financial_records(data: Mapping[str, Any], symbol: str, fetched_at: datetime, raw_payload_id: str | None) -> list[FinancialPeriodRecord]:
    records: list[FinancialPeriodRecord] = []
    for period in data.get("financials") or data.get("stockFinancialData") or []:
        if not isinstance(period, Mapping): continue
        period_end = _date(_first(period, "EndDate", "periodEnd", "date"), fallback=fetched_at.date())
        period_type = str(_first(period, "Type", "periodType") or "annual").lower()
        financial_map = _mapping(_first(period, "stockFinancialMap", "statements"))
        for code, statement_name in (("INC", "income"), ("BAL", "balance"), ("CAS", "cashflow")):
            entries = financial_map.get(code) or financial_map.get(code.lower()) or []
            line_items: dict[str, Any] = {}
            for entry in entries if isinstance(entries, Sequence) else []:
                if not isinstance(entry, Mapping): continue
                key = _first(entry, "key", "displayName")
                if key: line_items[str(key)] = _number(entry.get("value")) if _number(entry.get("value")) is not None else entry.get("value")
            if line_items:
                records.append(FinancialPeriodRecord(
                    symbol=symbol, statement=statement_name, period_end=period_end,
                    period_type=period_type, fiscal_year=str(_first(period, "FiscalYear", "fiscalYear") or "") or None,
                    line_items=line_items, availability_is_estimated=True,
                    **_provenance(fetched_at, raw_payload_id, _stable_id(symbol, statement_name, period_end, period_type)),
                ))
    return records


def _stock_evidence(data: Mapping[str, Any], symbol: str, fetched_at: datetime, raw_payload_id: str | None) -> list[EvidenceRecord]:
    evidence: list[EvidenceRecord] = []
    news = data.get("recentNews") or []
    for row in news if isinstance(news, Sequence) else []:
        if not isinstance(row, Mapping): continue
        published = _datetime(_first(row, "lastPublishedDate", "date", "publishedAt"), fallback=fetched_at)
        url = str(_first(row, "url", "link") or "")
        if url.startswith("/"): url = "https://www.livemint.com" + url
        title = str(_first(row, "headline", "title") or "")
        body = str(_first(row, "summary", "description", "body") or "")
        identifier = _stable_id(symbol, "news", _first(row, "id") or url or title)
        evidence.append(EvidenceRecord(
            id=identifier, symbol=symbol, kind="news", category="news", published_at=published,
            first_seen_at=fetched_at, title=title, body=body,
            canonical_url=url or f"indianapi://stock/{symbol}/news/{identifier}",
            **_provenance(fetched_at, raw_payload_id, _first(row, "id")),
        ))
    actions = _mapping(data.get("stockCorporateActionData"))
    for action_type, entries in actions.items():
        for row in entries if isinstance(entries, Sequence) else []:
            if not isinstance(row, Mapping): continue
            event_date = _date(_first(row, "xdDate", "exDate", "recordDate", "agmDate", "boardMeetDate", "sortDate"), fallback=fetched_at.date())
            title = str(_first(row, "remarks", "purpose") or action_type)
            identifier = _stable_id(symbol, action_type, event_date, title)
            evidence.append(EvidenceRecord(
                id=identifier, symbol=symbol, kind="corporate_action", category=str(action_type),
                published_at=_datetime(_first(row, "dateOfAnnouncement"), fallback=fetched_at),
                first_seen_at=fetched_at, title=title, canonical_url=f"indianapi://stock/{symbol}/actions/{identifier}",
                call_date=event_date,
                details={
                    "record_date": _date(row["recordDate"]).isoformat() if row.get("recordDate") else None,
                    "announcement_date": _date(row["dateOfAnnouncement"]).isoformat() if row.get("dateOfAnnouncement") else None,
                    "value": _number(row.get("value")), "ratio": _first(row, "ratio", "percentage"),
                    "currency": "INR", **dict(row),
                },
                # tickerId identifies the company, not this action. Using it
                # here collapses legitimate final/special dividends that share
                # an ex-date under the repository's natural uniqueness key.
                **_provenance(
                    fetched_at,
                    raw_payload_id,
                    _first(row, "id", "actionId", "corporateActionId") or identifier,
                ),
            ))
    return evidence


def parse_company(payload: Any, *, symbol: str, fetched_at: datetime, raw_payload_id: str | None = None) -> CompanyBundle:
    data = _mapping(_data(payload))
    canonical = symbol.strip().upper().removesuffix(".NS")
    profile = dict(_mapping(data.get("companyProfile")))
    if data.get("companyName") is not None: profile["companyName"] = data.get("companyName")
    if data.get("industry") is not None: profile["industry"] = data.get("industry")
    metrics = {
        "keyMetrics": data.get("keyMetrics") or {},
        "stockDetailsReusableData": data.get("stockDetailsReusableData") or {},
        "yearHigh": data.get("yearHigh"), "yearLow": data.get("yearLow"),
    }
    reusable = _mapping(data.get("stockDetailsReusableData"))
    own_metrics = {
        "reusable": reusable,
        "keyMetrics": data.get("keyMetrics") or {},
        "financials": data.get("stockFinancialData") or [],
    }
    analyst_view = {"analystView": data.get("analystView") or [], "recosBar": data.get("recosBar") or {}}
    vendor_labels = {"riskMeter": data.get("riskMeter") or {}, "averageRating": _deep_value(data, {_norm("averageRating")})}
    snapshot = CompanySnapshotRecord(
        symbol=canonical, observed_at=fetched_at, profile=profile, metrics=metrics,
        analyst_view=analyst_view, vendor_labels=vendor_labels,
        market_cap=_number(_first(reusable, "marketCap")),
        pe_ratio=_number(_first(reusable, "pPerEBasicExcludingExtraordinaryItemsTTM", "peRatio", "priceToEarnings")),
        pb_ratio=_metric(own_metrics, "priceToBookValueRatio", "pbRatio"),
        eps=_metric(own_metrics, "eps", "dilutedNormalizedEPS"),
        dividend_yield=_number(_first(reusable, "currentDividendYieldCommonStockPrimaryIssueLTM", "dividendYield")),
        roe=_metric(own_metrics, "returnOnAverageEquityTrailing12Month", "roe"),
        debt_to_equity=_number(_first(reusable, "totalDebtPerTotalEquityMostRecentQuarter", "debtToEquity")),
        **_provenance(fetched_at, raw_payload_id, _first(data, "id", "tickerId")),
    )
    analyst: list[AnalystRecord] = []
    for row in data.get("analystView") or []:
        if not isinstance(row, Mapping): continue
        measure = str(_first(row, "ratingName", "name", "measure") or "recommendation")
        value = _number(_first(row, "numberOfAnalystsLatest", "value", "ratingValue"))
        identifier = _stable_id(canonical, measure, fetched_at.date())
        analyst.append(AnalystRecord(
            id=identifier, symbol=canonical, measure=measure, snapshot_date=fetched_at.date(),
            value=value, unit="analysts", details=dict(row),
            **_provenance(fetched_at, raw_payload_id, identifier),
        ))
    return CompanyBundle(
        snapshots=(snapshot,), financial_periods=tuple(_financial_records(data, canonical, fetched_at, raw_payload_id)),
        evidence=tuple(_stock_evidence(data, canonical, fetched_at, raw_payload_id)), analyst=tuple(analyst),
        warnings=() if data else ("stock: empty or non-object payload",),
    )


def parse_historical_series(payload: Any, *, symbol: str, fetched_at: datetime, raw_payload_id: str | None = None) -> ParseResult:
    data = _data(payload)
    datasets = data.get("datasets", []) if isinstance(data, Mapping) else data
    records: list[HistoricalSeriesRecord] = []
    warnings: list[str] = []
    for dataset in datasets if isinstance(datasets, Sequence) else []:
        if not isinstance(dataset, Mapping): continue
        metric = str(_first(dataset, "metric", "label", "name") or "unknown")
        unit = _first(_mapping(dataset.get("meta")), "unit")
        for pair in dataset.get("values") or []:
            if not isinstance(pair, Sequence) or len(pair) < 2: continue
            parsed_date = _period_date(pair[0]) or _date(pair[0], fallback=fetched_at.date())
            records.append(HistoricalSeriesRecord(
                symbol=symbol, metric=metric, observation_date=parsed_date, value=_number(pair[1]), unit=str(unit) if unit else None,
                **_provenance(fetched_at, raw_payload_id, _stable_id(symbol, metric, parsed_date)),
            ))
    if not records: warnings.append("historical_data: no dated series observations")
    return ParseResult(tuple(records), tuple(warnings))


def parse_historical_stats(payload: Any, *, symbol: str, fetched_at: datetime, raw_payload_id: str | None = None) -> CompanyBundle:
    data = _mapping(_data(payload))
    financials: list[FinancialPeriodRecord] = []
    holdings: list[ShareholdingRecord] = []
    statement_sections = {
        "quarter_results": ("income", "quarterly"), "yoy_results": ("income", "annual"),
        "balancesheet": ("balance", "annual"), "cashflow": ("cashflow", "annual"), "ratios": ("ratios", "annual"),
    }
    for section, (statement, period_type) in statement_sections.items():
        metrics = _mapping(data.get(section))
        by_period: dict[date, dict[str, Any]] = {}
        for metric, values in metrics.items():
            if not isinstance(values, Mapping): continue
            for period, value in values.items():
                period_end = _period_date(period)
                if period_end is not None: by_period.setdefault(period_end, {})[str(metric)] = value
        for period_end, line_items in by_period.items():
            financials.append(FinancialPeriodRecord(
                symbol=symbol, statement=statement, period_end=period_end, period_type=period_type,
                fiscal_year=str(period_end.year), line_items=line_items, availability_is_estimated=True,
                **_provenance(fetched_at, raw_payload_id, _stable_id(symbol, section, period_end)),
            ))
    for section in ("shareholding_pattern_quarterly", "shareholding_pattern_yearly"):
        metrics = _mapping(data.get(section))
        for holder_class, periods in metrics.items():
            if not isinstance(periods, Mapping): continue
            for period, value in periods.items():
                period_end = _period_date(period)
                if period_end is None: continue
                holdings.append(ShareholdingRecord(
                    symbol=symbol, period_end=period_end, holder_class=str(holder_class), percentage=_number(value),
                    availability_is_estimated=True,
                    **_provenance(fetched_at, raw_payload_id, _stable_id(symbol, holder_class, period_end)),
                ))
    return CompanyBundle(financial_periods=tuple(financials), shareholding=tuple(holdings),
                         warnings=() if data else ("historical_stats: empty payload",))


def parse_statement(
    payload: Any,
    *,
    symbol: str,
    statement: str,
    period_type: str,
    fetched_at: datetime,
    raw_payload_id: str | None = None,
) -> ParseResult:
    """Normalize period-row or metric-by-period statement endpoint shapes."""

    value: Any = _data(payload)
    aliases = {
        "income": ("income", "income_statement", "profit_loss", "profitAndLoss"),
        "balance": ("balance", "balance_sheet", "balancesheet"),
        "cashflow": ("cashflow", "cash_flow", "cash_flow_statement"),
    }.get(statement, (statement,))
    if isinstance(value, Mapping):
        selected = _first(value, *aliases)
        if selected is not None: value = selected
    if isinstance(value, Mapping):
        selected = _first(value, period_type, "annual" if period_type.startswith("annual") else "quarterly")
        if selected is not None: value = selected

    by_period: dict[date, dict[str, Any]] = {}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for row in value:
            if not isinstance(row, Mapping): continue
            period = _period_date(_first(row, "period", "periodEnd", "endDate", "date"))
            if period is None: continue
            nested = _mapping(_first(row, "lineItems", "values", "statement", "metrics"))
            items = nested or {
                str(key): item for key, item in row.items()
                if _norm(key) not in {"period", "periodend", "enddate", "date", "fiscalyear", "type"}
            }
            by_period[period] = {
                key: _number(item) if _number(item) is not None else item for key, item in items.items()
            }
    elif isinstance(value, Mapping):
        for period_label, items in value.items():
            period = _period_date(period_label)
            if period is not None and isinstance(items, Mapping):
                by_period[period] = {
                    str(key): _number(item) if _number(item) is not None else item
                    for key, item in items.items()
                }
        if not by_period:
            for metric, periods in value.items():
                if not isinstance(periods, Mapping): continue
                for period_label, item in periods.items():
                    period = _period_date(period_label)
                    if period is not None:
                        by_period.setdefault(period, {})[str(metric)] = (
                            _number(item) if _number(item) is not None else item
                        )
    records = tuple(FinancialPeriodRecord(
        symbol=symbol, statement=statement, period_end=period, period_type=period_type,
        fiscal_year=str(period.year), line_items=items, availability_is_estimated=True,
        **_provenance(fetched_at, raw_payload_id, _stable_id(symbol, statement, period_type, period)),
    ) for period, items in sorted(by_period.items()))
    return ParseResult(records, () if records else (f"statement:{statement}:{period_type}: no periods",))


def parse_evidence(payload: Any, *, symbol: str, kind: str, fetched_at: datetime, raw_payload_id: str | None = None) -> ParseResult:
    records: list[EvidenceRecord] = []
    warnings: list[str] = []
    for index, row in enumerate(_collection_rows(payload)):
        title = str(_first(row, "title", "headline", "subject", "purpose", "rating") or "")
        body = str(_first(row, "body", "text", "summary", "description", "remarks", "content") or "")
        url = str(_first(row, "url", "link", "documentUrl", "pdfUrl") or "")
        published = _datetime(_first(row, "publishedAt", "published_at", "date", "announcementDate", "callDate", "ratingDate"), fallback=fetched_at)
        identifier = _stable_id(symbol, kind, _first(row, "id", "documentId") or url or title or index)
        resolved_url = url or f"indianapi://{kind}/{symbol}/{identifier}"
        category = str(_first(row, "category", "type", "documentType", "actionType") or kind)
        details = dict(row)
        call_date = published.date()
        if kind == "corporate_action":
            call_date = _date(_first(row, "exDate", "xdDate", "recordDate", "date"), fallback=published.date())
            record_date = _first(row, "recordDate")
            announcement_date = _first(row, "announcementDate", "dateOfAnnouncement")
            details.update({
                "action_type": category,
                "record_date": _date(record_date).isoformat() if record_date else None,
                "announcement_date": _date(announcement_date).isoformat() if announcement_date else None,
                "value": _number(_first(row, "value", "amount", "dividend")),
                "ratio": _first(row, "ratio", "percentage"),
                "currency": str(_first(row, "currency") or "INR"),
            })
        provider_record_id = _first(row, "id", "documentId")
        records.append(EvidenceRecord(
            id=identifier, symbol=symbol, kind=kind, category=category, published_at=published,
            first_seen_at=fetched_at, title=title or f"{kind.replace('_', ' ').title()} — {symbol}",
            body=body, canonical_url=resolved_url, call_date=call_date, details=details,
            **_provenance(fetched_at, raw_payload_id, provider_record_id or identifier),
        ))
    if not records and payload is not None: warnings.append(f"{kind}: payload contained no records")
    return ParseResult(tuple(records), tuple(warnings))


def parse_indices(payload: Any, *, fetched_at: datetime, raw_payload_id: str | None = None) -> ParseResult:
    records: list[IndexLevelRecord] = []
    warnings: list[str] = []
    for index, row in enumerate(_collection_rows(payload)):
        code = _first(row, "index", "indexName", "name", "symbol")
        value = _number(_first(row, "value", "last", "ltp", "price", "close"))
        if not code or value is None:
            warnings.append(f"indices[{index}]: missing name or value")
            continue
        observed = _index_timestamp(row, fetched_at)
        exchange = str(_first(row, "exchange", "exchangeType") or "NSE").strip().upper()
        if exchange == "NSI":
            exchange = "NSE"
        records.append(IndexLevelRecord(
            index_code=_canonical_index_code(code), observed_at=observed, value=value,
            change=_number(_first(row, "change", "netChange")),
            change_percent=_number(_first(row, "percentChange", "changePercent", "pChange")),
            exchange=exchange,
            **_provenance(fetched_at, raw_payload_id, _first(row, "tickerId", "id") or index),
        ))
    if not records:
        warnings.append("indices: no usable levels")
    return ParseResult(tuple(records), tuple(warnings))


def parse_movers(payload: Any, *, list_kind: str, fetched_at: datetime, raw_payload_id: str | None = None) -> ParseResult:
    records: list[MarketMoverRecord] = []
    for index, row in enumerate(_collection_rows(payload)):
        symbol = _first(row, "symbol", "nseCode", "ticker", "stockName", "exchangeCodeNse")
        if not symbol: continue
        identifier = _stable_id(list_kind, fetched_at.isoformat(), symbol, index)
        records.append(MarketMoverRecord(
            id=identifier, list_kind=list_kind, observed_at=fetched_at, symbol=str(symbol),
            rank=_integer(_first(row, "rank")) or index + 1,
            price=_number(_first(row, "price", "ltp", "lastPrice")),
            change=_number(_first(row, "change", "netChange")),
            change_percent=_number(_first(row, "percentChange", "changePercent", "pChange")),
            volume=_number(_first(row, "volume", "totalTradedVolume")),
            vendor_labels={key: value for key, value in row.items() if _norm(key) in {"overallrating", "trend", "label"}},
            **_provenance(fetched_at, raw_payload_id, _first(row, "id") or index),
        ))
    return ParseResult(tuple(records), () if records else (f"{list_kind}: no mover records",))


def parse_analyst(payload: Any, *, symbol: str, measure: str, fetched_at: datetime, raw_payload_id: str | None = None) -> ParseResult:
    records: list[AnalystRecord] = []
    skipped = 0
    for row in _collection_rows(payload):
        value = _number(_first(row, "value", "target", "targetPrice", "estimate", "mean", "price"))
        if value is None:
            skipped += 1
            continue
        provider_age = str(_first(row, "age") or "") or None
        snapshot_date = _analyst_snapshot_date(row, fetched_at)
        parsed_measure = str(_first(row, "measure", "name", "period") or measure)
        provider_id = _first(row, "id", "snapshotId", "estimateId")
        identifier = _stable_id(
            symbol,
            parsed_measure,
            snapshot_date,
            provider_age,
            provider_id,
        )
        records.append(AnalystRecord(
            id=identifier, symbol=symbol, measure=parsed_measure,
            snapshot_date=snapshot_date, value=value, unit=str(_first(row, "unit") or "INR"),
            provider_age=provider_age, details=dict(row),
            **_provenance(fetched_at, raw_payload_id, provider_id or identifier),
        ))
    return ParseResult(
        tuple(records),
        () if records else (f"{measure}: no usable analyst values",),
        skipped,
    )


__all__ = [
    "CompanyBundle", "PARSER_VERSION", "ParseResult", "parse_analyst", "parse_company",
    "parse_evidence", "parse_historical_series", "parse_historical_stats", "parse_indices",
    "parse_live_quotes", "parse_movers", "parse_statement",
]
