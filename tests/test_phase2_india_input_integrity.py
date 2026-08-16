"""Phase 2 India sector, interim-statement, and entity-relevance gates."""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from investment_research.data.projection.india.india_evidence import IndiaStoredEvidenceFeeder
from investment_research.data.projection.india.india_fundamental import IndiaFundamentalAdapter
from investment_research.data.reference.india_sectors import (
    UNCLASSIFIED_SECTOR,
    canonicalize_india_sector,
    resolve_india_sector,
)
from investment_research.data.store.records import EvidenceRecord
from investment_research.contracts.evidence import IngestionRequest


def test_reviewed_three_stock_sector_resolution_is_canonical_or_explicit() -> None:
    cesc = resolve_india_sector(provider_sectors=("Utilities",))
    hdfc = resolve_india_sector(industries=("Private Sector Bank",))
    tcs = resolve_india_sector(provider_sectors=("Technology",), industries=("IT Services",))
    missing = resolve_india_sector(provider_sectors=("UNKNOWN",), industries=("N/A",))

    assert cesc.sector == "Energy"
    assert hdfc.sector == "Banks"
    assert tcs.sector == "Information Technology"
    assert missing.sector == UNCLASSIFIED_SECTOR
    assert canonicalize_india_sector("Oil, Gas & Consumable Fuels") == "Energy"


def _financial_row(
    statement: str,
    period_end: date,
    period_type: str,
    values: dict,
) -> SimpleNamespace:
    return SimpleNamespace(
        statement=statement,
        period_end=period_end,
        period_type=period_type,
        line_items=values,
        scale=1.0,
        available_at=datetime(2026, 5, 15, tzinfo=timezone.utc),
    )


def _financial_rows(*, quarterly_count: int = 4) -> list[SimpleNamespace]:
    rows: list[SimpleNamespace] = []
    for year, revenue in ((2023, 800.0), (2024, 900.0), (2025, 1000.0)):
        end = date(year, 3, 31)
        rows.extend(
            [
                _financial_row(
                    "income",
                    end,
                    "annual",
                    {
                        "TotalRevenue": revenue,
                        "OperatingIncome": revenue * 0.20,
                        "NetIncome": revenue * 0.15,
                        "EBITDA": revenue * 0.24,
                    },
                ),
                _financial_row(
                    "cash",
                    end,
                    "annual",
                    {
                        "FreeCashFlow": revenue * 0.12,
                        "CashfromOperatingActivities": revenue * 0.18,
                    },
                ),
                _financial_row(
                    "balance",
                    end,
                    "annual",
                    {
                        "TotalDebt": 100.0,
                        "Cash": 80.0,
                        "TotalEquity": 500.0,
                        "CurrentAssets": 300.0,
                        "CurrentLiabilities": 150.0,
                        "TotalAssets": 900.0,
                    },
                ),
            ]
        )
    quarters = [
        date(2025, 6, 30),
        date(2025, 9, 30),
        date(2025, 12, 31),
        date(2026, 3, 31),
    ][-quarterly_count:]
    for index, end in enumerate(quarters, start=1):
        rows.extend(
            [
                _financial_row(
                    "income",
                    end,
                    "quarterly",
                    {
                        "Total Revenue": 275.0 + index,
                        "Operating Income": 55.0,
                        "Net Income": 40.0,
                        "EBITDA": 65.0,
                    },
                ),
                _financial_row(
                    "cash",
                    end,
                    "quarterly",
                    {"Free Cash Flow": 32.0, "Operating Cash Flow": 48.0},
                ),
                _financial_row(
                    "balance",
                    end,
                    "quarterly",
                    {
                        "Total Debt": 90.0,
                        "Cash": 95.0,
                        "Stockholders Equity": 560.0,
                        "Current Assets": 330.0,
                        "Current Liabilities": 145.0,
                        "Total Assets": 980.0,
                    },
                ),
            ]
        )
    return rows


class _CompanyRepository:
    engine = None

    def __init__(self, rows: list[SimpleNamespace]) -> None:
        self.rows = rows
        self.company = SimpleNamespace(
            profile={"mgSector": "Technology", "mgIndustry": "IT Services"},
            market_cap=10_000.0,
            pe_ratio=24.0,
            pb_ratio=5.0,
            roe=0.22,
            debt_to_equity=0.18,
            dividend_yield=0.01,
            currency="INR",
            observed_at=datetime(2026, 5, 15, tzinfo=timezone.utc),
            available_at=datetime(2026, 5, 15, tzinfo=timezone.utc),
        )

    def latest_snapshot(self, _ticker: str, *, known_by: datetime):
        return self.company

    def financials(self, _ticker: str, *, known_by: datetime):
        return list(self.rows)


class _NoSymbolRepository:
    def resolve(self, _ticker: str):
        return None


def test_india_adapter_applies_fresher_complete_interim_overlay() -> None:
    snapshot = IndiaFundamentalAdapter(
        _CompanyRepository(_financial_rows()),
        symbol_repository=_NoSymbolRepository(),
    ).snapshot(
        "TCS.NS",
        known_by=datetime(2026, 8, 13, tzinfo=timezone.utc),
    )

    assert snapshot is not None
    assert snapshot.sector == "Information Technology"
    assert snapshot.statement_basis == "unaudited_interim_ttm"
    assert snapshot.effective_period_end == "2026-03-31"
    assert snapshot.derived_metrics["latest_revenue"] == pytest.approx(1110.0)
    assert snapshot.derived_metrics["latest_total_debt"] == 90.0
    assert snapshot.field_provenance["latest_revenue"]["source"] == "indianapi_store:quarterly_ttm"
    assert snapshot.source_freshness["interim_overlay"]["applied"] is True


def test_partial_ttm_flow_is_not_annualized() -> None:
    snapshot = IndiaFundamentalAdapter(
        _CompanyRepository(_financial_rows(quarterly_count=3)),
        symbol_repository=_NoSymbolRepository(),
    ).snapshot(
        "TCS.NS",
        known_by=datetime(2026, 8, 13, tzinfo=timezone.utc),
    )

    assert snapshot is not None
    assert snapshot.derived_metrics["latest_revenue"] == 1000.0
    diagnostics = snapshot.source_freshness["interim_overlay"]["diagnostics"]
    assert any("latest_revenue has 3 usable quarter" in item for item in diagnostics)


class _EvidenceRepository:
    def __init__(self, records: list[EvidenceRecord]) -> None:
        self.records = records

    def signals(self, *_args, **_kwargs):
        return list(self.records)


class _AliasStore:
    def resolve(self, ticker: str, market: str | None = None):
        return SimpleNamespace(ticker=ticker)

    def match_entity(self, _company, text: str, *, contains_financial_keywords: bool):
        matched = "reliance" in str(text or "").lower()
        return SimpleNamespace(matched=matched)


def _evidence(identifier: str, title: str, body: str, *, kind: str = "news", category: str = "news") -> EvidenceRecord:
    timestamp = datetime(2026, 8, 12, 10, 0, tzinfo=timezone.utc)
    return EvidenceRecord(
        id=identifier,
        symbol="RELIANCE",
        kind=kind,
        category=category,
        published_at=timestamp,
        first_seen_at=timestamp,
        title=title,
        body=body,
        canonical_url=f"https://example.com/{identifier}",
        source="indianapi",
    )


def test_index_wrap_mention_is_dropped_but_company_news_and_filings_pass() -> None:
    records = [
        _evidence(
            "wrap",
            "Nifty market wrap: stocks end higher",
            "Reliance was one of fifty index constituents mentioned in the session summary. " * 3,
        ),
        _evidence(
            "company",
            "Reliance reports stronger quarterly profit",
            "Reliance revenue, profit and cash flow improved during the quarter. " * 3,
        ),
        _evidence(
            "filing",
            "Quarterly financial results",
            "Revenue, earnings and cash flow filing details. " * 3,
            kind="announcement",
            category="financial_results",
        ),
    ]
    feeder = IndiaStoredEvidenceFeeder(
        _EvidenceRepository(records),
        alias_store=_AliasStore(),
    )
    signals = feeder.safe_fetch(
        IngestionRequest(
            ticker="RELIANCE.NS",
            as_of=datetime(2026, 8, 13, tzinfo=timezone.utc),
            lookback_days=7,
        )
    )

    assert [signal.source_id for signal in signals] == ["company", "filing"]
    assert signals[0].salience == 0.90
    assert signals[1].source_credibility == 0.88
    report = feeder.last_entity_gate_report
    assert report["screened"] == 3
    assert report["accepted"] == 2
    assert report["discard_reasons"] == {"index_or_listicle_low_salience": 1}
