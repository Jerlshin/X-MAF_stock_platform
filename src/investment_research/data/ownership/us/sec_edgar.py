"""Official SEC submissions/document connector for Form 4 and 13F records."""

from __future__ import annotations

import os
import threading
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime
from typing import Any, Iterable, Mapping

import requests

from investment_research.data.ownership.schemas import InsiderTransaction, InstitutionalHolding
from investment_research.data.ownership.store import OwnershipStore


SUBMISSIONS_ROOT = "https://data.sec.gov/submissions"
ARCHIVES_ROOT = "https://www.sec.gov/Archives/edgar/data"


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _first_text(node: ET.Element, name: str) -> str:
    for element in node.iter():
        if _local_name(element.tag) == name and element.text:
            return element.text.strip()
    return ""


def _field_text(node: ET.Element, name: str) -> str:
    for element in node.iter():
        if _local_name(element.tag) != name:
            continue
        direct = (element.text or "").strip()
        if direct:
            return direct
        nested = _first_text(element, "value")
        if nested:
            return nested
    return ""


def _float(value: Any) -> float | None:
    try:
        parsed = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return parsed if parsed == parsed else None


def _role(root: ET.Element) -> str:
    relationship = next(
        (element for element in root.iter() if _local_name(element.tag) == "reportingOwnerRelationship"),
        None,
    )
    if relationship is None:
        return ""
    roles = []
    for xml_name, label in (
        ("isDirector", "Director"),
        ("isOfficer", "Officer"),
        ("isTenPercentOwner", "10% Owner"),
        ("isOther", "Other"),
    ):
        if _first_text(relationship, xml_name).lower() in {"1", "true"}:
            roles.append(label)
    officer_title = _first_text(relationship, "officerTitle")
    if officer_title:
        roles.append(officer_title)
    return ", ".join(dict.fromkeys(roles))


def parse_form4_xml(
    xml_text: str,
    *,
    filing_date: str,
    source_url: str,
    accession_number: str = "",
    expected_ticker: str | None = None,
) -> list[InsiderTransaction]:
    """Parse non-derivative Form 4 transactions from an official XML filing."""

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError("Invalid Form 4 XML") from exc
    ticker = (_first_text(root, "issuerTradingSymbol") or expected_ticker or "").upper()
    if not ticker:
        raise ValueError("Form 4 XML does not identify issuerTradingSymbol")
    if expected_ticker and ticker != expected_ticker.upper():
        raise ValueError(f"Form 4 ticker mismatch: expected {expected_ticker}, found {ticker}")
    owner_name = _first_text(root, "rptOwnerName")
    role = _role(root)
    transactions = [
        element for element in root.iter() if _local_name(element.tag) == "nonDerivativeTransaction"
    ]
    records: list[InsiderTransaction] = []
    for index, transaction in enumerate(transactions):
        transaction_date = _field_text(transaction, "transactionDate")
        code = _first_text(transaction, "transactionCode")
        shares = _float(_field_text(transaction, "transactionShares"))
        side = _field_text(transaction, "transactionAcquiredDisposedCode").upper()
        if not transaction_date or not code or shares is None or shares <= 0 or side not in {"A", "D"}:
            continue
        price = _float(_field_text(transaction, "transactionPricePerShare"))
        shares_after = _float(_field_text(transaction, "sharesOwnedFollowingTransaction"))
        record_id = f"{accession_number or source_url}#non-derivative-{index}"
        records.append(
            InsiderTransaction(
                source_id=record_id,
                ticker=ticker,
                transaction_date=transaction_date,
                filing_date=filing_date,
                insider_name=owner_name,
                role=role,
                transaction_code=code,
                shares=shares,
                acquisition_disposition=side,
                price=price,
                shares_after=shares_after,
                source="sec_form4",
                source_document_url=source_url,
            )
        )
    return records


def parse_13f_information_table(
    xml_text: str,
    *,
    filing_date: str,
    as_of_date: str,
    institution_name: str,
    manager_cik: str,
    source_url: str,
    accession_number: str = "",
    cusip_to_ticker: Mapping[str, str] | None = None,
) -> list[InstitutionalHolding]:
    """Parse a 13F information table, retaining only explicitly mapped CUSIPs."""

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError("Invalid 13F information-table XML") from exc
    ticker_map = {str(key).strip().upper(): value for key, value in (cusip_to_ticker or {}).items()}
    records: list[InstitutionalHolding] = []
    info_tables = [element for element in root.iter() if _local_name(element.tag) == "infoTable"]
    for index, item in enumerate(info_tables):
        cusip = _first_text(item, "cusip").upper()
        ticker = str(ticker_map.get(cusip, "")).strip().upper()
        shares = _float(_first_text(item, "sshPrnamt"))
        value_thousands = _float(_first_text(item, "value"))
        if not ticker or not cusip or shares is None or value_thousands is None:
            continue
        records.append(
            InstitutionalHolding(
                source_id=f"{accession_number or source_url}#holding-{index}-{cusip}",
                ticker=ticker,
                as_of_date=as_of_date,
                filing_date=filing_date,
                institution_name=institution_name,
                manager_cik=str(manager_cik),
                cusip=cusip,
                shares=shares,
                value_usd=value_thousands * 1_000.0,
                source="sec_13f",
                source_document_url=source_url,
            )
        )
    return records


class SecEdgarClient:
    """Rate-limited reader for SEC submissions and archive documents."""

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        session: requests.Session | None = None,
        timeout: tuple[float, float] = (4.0, 20.0),
        minimum_interval_seconds: float = 0.12,
    ) -> None:
        self.user_agent = (user_agent if user_agent is not None else os.getenv("SEC_USER_AGENT", "")).strip()
        self.session = session or requests.Session()
        self.timeout = timeout
        self.minimum_interval_seconds = max(0.0, float(minimum_interval_seconds))
        self._last_request = 0.0
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return bool(self.user_agent) and "your" not in self.user_agent.lower() and "@" in self.user_agent

    def _get(self, url: str) -> requests.Response:
        if not self.available:
            raise RuntimeError("SEC_USER_AGENT must contain an application/contact email")
        with self._lock:
            wait_for = self.minimum_interval_seconds - (time.monotonic() - self._last_request)
            if wait_for > 0:
                time.sleep(wait_for)
            response = self.session.get(
                url,
                headers={"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"},
                timeout=self.timeout,
            )
            self._last_request = time.monotonic()
        response.raise_for_status()
        return response

    def submissions(self, cik: str | int) -> dict[str, Any]:
        payload = self._get(f"{SUBMISSIONS_ROOT}/CIK{int(cik):010d}.json").json()
        if not isinstance(payload, dict):
            raise ValueError("SEC submissions response must be a JSON object")
        return payload

    def recent_filings(self, cik: str | int, forms: Iterable[str]) -> list[dict[str, str]]:
        payload = self.submissions(cik)
        recent = payload.get("filings", {}).get("recent", {})
        if not isinstance(recent, dict):
            return []
        wanted = {str(form).upper() for form in forms}
        columns = {
            key: value for key, value in recent.items() if isinstance(value, list)
        }
        row_count = max((len(value) for value in columns.values()), default=0)
        records = []
        for index in range(row_count):
            record = {
                key: str(value[index]) if index < len(value) and value[index] is not None else ""
                for key, value in columns.items()
            }
            if record.get("form", "").upper() in wanted:
                records.append(record)
        return records

    @staticmethod
    def document_url(cik: str | int, accession_number: str, primary_document: str) -> str:
        accession = str(accession_number).replace("-", "")
        return f"{ARCHIVES_ROOT}/{int(cik)}/{accession}/{primary_document}"

    def text(self, url: str) -> str:
        return self._get(url).text


class SecOwnershipFetcher:
    """Fetch and persist structured SEC ownership records."""

    def __init__(self, client: SecEdgarClient | None = None, store: OwnershipStore | None = None) -> None:
        self.client = client or SecEdgarClient()
        self.store = store

    def fetch_form4(self, *, cik: str | int, ticker: str, since: str | date) -> list[InsiderTransaction]:
        since_date = datetime.fromisoformat(str(since)[:10]).date()
        records: list[InsiderTransaction] = []
        for filing in self.client.recent_filings(cik, {"4", "4/A"}):
            filing_date = filing.get("filingDate", "")
            try:
                if datetime.fromisoformat(filing_date).date() < since_date:
                    continue
            except ValueError:
                continue
            accession = filing.get("accessionNumber", "")
            document = filing.get("primaryDocument", "")
            if not accession or not document:
                continue
            url = self.client.document_url(cik, accession, document)
            parsed = parse_form4_xml(
                self.client.text(url),
                filing_date=filing_date,
                source_url=url,
                accession_number=accession,
                expected_ticker=ticker,
            )
            records.extend(parsed)
        if self.store is not None:
            self.store.save_many(records)
        return records

    def fetch_13f_information_table(
        self,
        *,
        document_url: str,
        filing_date: str,
        as_of_date: str,
        institution_name: str,
        manager_cik: str | int,
        accession_number: str = "",
        cusip_to_ticker: Mapping[str, str] | None = None,
    ) -> list[InstitutionalHolding]:
        """Fetch a located official 13F information table and persist mapped holdings."""

        records = parse_13f_information_table(
            self.client.text(document_url),
            filing_date=filing_date,
            as_of_date=as_of_date,
            institution_name=institution_name,
            manager_cik=str(manager_cik),
            source_url=document_url,
            accession_number=accession_number,
            cusip_to_ticker=cusip_to_ticker,
        )
        if self.store is not None:
            self.store.save_many(records)
        return records
