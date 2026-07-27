"""Cookie-aware NSE connectors with flexible parsers for public disclosure JSON."""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from typing import Any, Iterable

import requests

from investment_research.data.ownership.schemas import (
    DealEvent,
    InsiderTransaction,
    OwnershipSnapshot,
)
from investment_research.data.ownership.store import OwnershipStore


NSE_HOME = "https://www.nseindia.com"
NSE_LARGE_DEALS_URL = f"{NSE_HOME}/api/snapshot-capital-market-largedeal"
NSE_SHAREHOLDING_URL = f"{NSE_HOME}/api/corporate-share-holdings-master"
NSE_INSIDER_URL = f"{NSE_HOME}/api/corporates-pit"
NSE_INSIDER_PAGE = f"{NSE_HOME}/companies-listing/corporate-filings-insider-trading"


def _first(record: dict[str, Any], *keys: str) -> Any:
    lower = {str(key).lower(): value for key, value in record.items()}
    for key in keys:
        if key in record:
            return record[key]
        if key.lower() in lower:
            return lower[key.lower()]
    return None


def _date(value: Any) -> str:
    text = str(value or "").strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%y"):
        try:
            return datetime.strptime(text[:10] if fmt == "%Y-%m-%d" else text[:11], fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"Unsupported NSE date: {value!r}")


def _number(value: Any) -> float | None:
    if value in (None, "", "-"):
        return None
    try:
        parsed = float(str(value).replace(",", "").replace("%", ""))
    except (TypeError, ValueError):
        return None
    return parsed if parsed == parsed else None


def _ticker(symbol: Any) -> str:
    normalized = str(symbol or "").strip().upper()
    if normalized.endswith(".NS"):
        return normalized
    return f"{normalized}.NS" if normalized else ""


def _stable_id(*parts: Any) -> str:
    joined = "|".join(str(part or "").strip() for part in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def parse_large_deals(payload: Any) -> list[DealEvent]:
    """Normalize current NSE bulk/block deal payload variants."""

    if not isinstance(payload, dict):
        return []
    groups: list[tuple[str, Iterable[Any]]] = []
    for keys, deal_type in (
        (("bulk_deals", "bulkDeals", "BULK_DEALS_DATA", "bulk"), "BULK"),
        (("block_deals", "blockDeals", "BLOCK_DEALS_DATA", "block"), "BLOCK"),
    ):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                groups.append((deal_type, value))
                break

    events: list[DealEvent] = []
    for deal_type, rows in groups:
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = _first(row, "symbol", "SYMBOL")
            trade_date = _first(row, "date", "tradeDate", "trade_date")
            client = _first(row, "clientName", "client_name", "client") or ""
            side = _first(row, "buySell", "buy_sell", "side")
            quantity = _number(_first(row, "qty", "quantity", "tradedQuantity"))
            price = _number(_first(row, "watp", "price", "tradePrice"))
            if not symbol or not trade_date or not side or quantity is None or quantity <= 0 or price is None:
                continue
            try:
                normalized_date = _date(trade_date)
                events.append(
                    DealEvent(
                        source_id=str(_first(row, "id", "source_id") or _stable_id(
                            deal_type, symbol, normalized_date, client, side, quantity, price
                        )),
                        ticker=_ticker(symbol),
                        trade_date=normalized_date,
                        client_name=str(client),
                        buy_sell=str(side),
                        quantity=quantity,
                        price=price,
                        deal_type=deal_type,
                        exchange="NSE",
                        source="nse_large_deals",
                        source_document_url=NSE_LARGE_DEALS_URL,
                    )
                )
            except ValueError:
                continue
    return events


def parse_shareholding_rows(payload: Any, *, ticker: str) -> list[OwnershipSnapshot]:
    """Normalize NSE shareholding summaries while preserving filing availability."""

    if isinstance(payload, dict):
        rows = next(
            (payload.get(key) for key in ("data", "records", "shareholding") if isinstance(payload.get(key), list)),
            [],
        )
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    snapshots: list[OwnershipSnapshot] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        as_of = _first(row, "asOnDate", "as_on_date", "date", "quarterEndDate")
        filed = _first(row, "submissionDate", "filingDate", "broadcastDate", "submission_date")
        if not as_of or not filed:
            continue
        source_url = str(_first(row, "xbrl", "xbrlFile", "fileUrl", "attachment") or "")
        if source_url.startswith("/"):
            source_url = f"{NSE_HOME}{source_url}"
        try:
            snapshots.append(
                OwnershipSnapshot(
                    ticker=_ticker(ticker),
                    market="INDIA",
                    as_of_date=_date(as_of),
                    filing_date=_date(filed),
                    promoter_pct=_number(_first(
                        row,
                        "promoterAndPromoterGroup",
                        "promoterGroupPct",
                        "promoter_pct",
                        "pr_and_prgrp",
                    )),
                    promoter_pledged_pct=_number(_first(
                        row, "promoterPledgedPct", "pledgedPercentage", "promoter_pledged_pct"
                    )),
                    fii_pct=_number(_first(row, "fiiPct", "fpiPct", "fii_pct")),
                    dii_pct=_number(_first(row, "diiPct", "dii_pct")),
                    mf_pct=_number(_first(row, "mutualFundPct", "mf_pct")),
                    public_pct=_number(_first(row, "publicShareholding", "public_pct", "public")),
                    source="nse_shareholding",
                    source_document_url=source_url,
                )
            )
        except ValueError:
            continue
    return snapshots


def parse_insider_rows(
    payload: Any,
    *,
    ticker: str | None = None,
) -> list[InsiderTransaction]:
    """Normalize NSE Regulation 7(2) insider-trading disclosure rows.

    Only explicit market purchases and market sales receive ``P``/``S`` codes,
    which are the directional codes used by the ownership overlay. Gifts,
    pledges, inter-se transfers, and other non-market modes remain auditable in
    the store with code ``O`` but do not change the directional signal.
    """

    if isinstance(payload, dict):
        rows = next(
            (
                payload.get(key)
                for key in ("data", "records", "insiderTrading", "rows")
                if isinstance(payload.get(key), list)
            ),
            [],
        )
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []

    wanted = _ticker(ticker) if ticker else ""
    transactions: list[InsiderTransaction] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = _ticker(_first(row, "symbol", "SYMBOL"))
        if not symbol or (wanted and symbol != wanted):
            continue
        shares = _number(
            _first(
                row,
                "secAcq",
                "securitiesAcquiredDisposed",
                "numberOfSecurities",
                "quantity",
            )
        )
        transaction_date = _first(
            row,
            "acqtoDt",
            "acqfromDt",
            "transactionDate",
            "dateOfAllotment",
        )
        filing_date = _first(
            row,
            "date",
            "broadcastDate",
            "filingDate",
            "intimDt",
        )
        insider_name = str(
            _first(row, "acqName", "insiderName", "nameOfAcquirerDisposer") or ""
        ).strip()
        if (
            shares is None
            or shares <= 0
            or not transaction_date
            or not filing_date
            or not insider_name
        ):
            continue

        mode = str(_first(row, "acqMode", "modeOfAcquisition", "mode") or "").strip()
        transaction_type = str(
            _first(row, "tdpTransactionType", "transactionType", "acquisitionDisposal")
            or ""
        ).strip()
        direction_text = f"{mode} {transaction_type}".lower()
        if "market purchase" in direction_text:
            code, side = "P", "A"
        elif "market sale" in direction_text:
            code, side = "S", "D"
        else:
            disposition = any(
                marker in transaction_type.lower()
                for marker in ("sell", "sale", "disposal", "disposed")
            )
            code, side = "O", ("D" if disposition else "A")

        source_url = str(_first(row, "xbrl", "attachment", "fileUrl") or "").strip()
        if source_url.startswith("/"):
            source_url = f"{NSE_HOME}{source_url}"
        value = _number(_first(row, "secVal", "securityValue", "transactionValue"))
        price = value / shares if value is not None and value >= 0 else None
        shares_after = _number(
            _first(row, "afterAcqSharesNo", "postTransactionShares", "sharesAfter")
        )
        try:
            normalized_transaction_date = _date(transaction_date)
            normalized_filing_date = _date(filing_date)
            transactions.append(
                InsiderTransaction(
                    source_id=str(
                        _first(row, "id", "source_id")
                        or _stable_id(
                            symbol,
                            normalized_filing_date,
                            normalized_transaction_date,
                            insider_name,
                            shares,
                            mode,
                        )
                    ),
                    ticker=symbol,
                    transaction_date=normalized_transaction_date,
                    filing_date=normalized_filing_date,
                    insider_name=insider_name,
                    role=str(
                        _first(row, "personCategory", "categoryOfPerson", "role")
                        or ""
                    ),
                    transaction_code=code,
                    shares=shares,
                    acquisition_disposition=side,
                    price=price,
                    shares_after=shares_after,
                    source="nse_insider_trading",
                    source_document_url=source_url or NSE_INSIDER_PAGE,
                )
            )
        except ValueError:
            continue
    return transactions


class NseOwnershipClient:
    """Public NSE endpoint reader with a browser-like cookie bootstrap."""

    def __init__(
        self,
        *,
        session: requests.Session | None = None,
        timeout: tuple[float, float] = (5.0, 20.0),
    ) -> None:
        self.session = session or requests.Session()
        self.timeout = timeout
        self.headers = {
            "User-Agent": "Mozilla/5.0 (compatible; StockStartAI/1.0; research ingestion)",
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": NSE_HOME,
        }
        self._bootstrapped = False

    def _bootstrap(self) -> None:
        if self._bootstrapped:
            return
        response = self.session.get(NSE_HOME, headers=self.headers, timeout=self.timeout)
        response.raise_for_status()
        self._bootstrapped = True

    def _json(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        referer: str | None = None,
    ) -> Any:
        self._bootstrap()
        headers = dict(self.headers)
        if referer:
            headers["Referer"] = referer
        response = self.session.get(url, params=params, headers=headers, timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    def large_deals(self) -> Any:
        return self._json(NSE_LARGE_DEALS_URL)

    def shareholding(self, symbol: str, *, index: str = "equities") -> Any:
        if index not in {"equities", "sme"}:
            raise ValueError("index must be equities or sme")
        return self._json(
            NSE_SHAREHOLDING_URL,
            params={"index": index, "symbol": symbol.upper().removesuffix(".NS")},
        )

    def insider_trades(
        self,
        start: str | date,
        end: str | date,
        *,
        index: str = "equities",
    ) -> Any:
        if index not in {"equities", "sme"}:
            raise ValueError("index must be equities or sme")
        start_date = datetime.fromisoformat(str(start)[:10]).date()
        end_date = datetime.fromisoformat(str(end)[:10]).date()
        if end_date < start_date:
            raise ValueError("NSE insider end date cannot precede start date")
        return self._json(
            NSE_INSIDER_URL,
            params={
                "index": index,
                "from_date": start_date.strftime("%d-%m-%Y"),
                "to_date": end_date.strftime("%d-%m-%Y"),
            },
            referer=NSE_INSIDER_PAGE,
        )


class NseOwnershipFetcher:
    def __init__(self, client: NseOwnershipClient | None = None, store: OwnershipStore | None = None) -> None:
        self.client = client or NseOwnershipClient()
        self.store = store

    def fetch_deals(self, *, ticker: str | None = None) -> list[DealEvent]:
        events = parse_large_deals(self.client.large_deals())
        if ticker:
            wanted = _ticker(ticker)
            events = [event for event in events if event.ticker == wanted]
        if self.store is not None:
            self.store.save_many(events)
        return events

    def fetch_shareholding(self, *, ticker: str, index: str = "equities") -> list[OwnershipSnapshot]:
        records = parse_shareholding_rows(self.client.shareholding(ticker, index=index), ticker=ticker)
        if self.store is not None:
            self.store.save_many(records)
        return records

    def fetch_insider_trades(
        self,
        *,
        ticker: str | None = None,
        start: str | date,
        end: str | date,
        index: str = "equities",
    ) -> list[InsiderTransaction]:
        records = parse_insider_rows(
            self.client.insider_trades(start, end, index=index),
            ticker=ticker,
        )
        if self.store is not None:
            self.store.save_many(records)
        return records
