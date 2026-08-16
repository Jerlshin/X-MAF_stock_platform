from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from investment_research.platform.settings.india_provider import IndiaDataSettings
from investment_research.data.ingestion.india_coordinator import IndiaIngestionCoordinator
from investment_research.data.acquisition.india.parsers.normalized import (
    parse_company,
    parse_evidence,
    parse_historical_stats,
)
from investment_research.data.store.engine import create_schema, dispose_engine, get_engine
from investment_research.data.store.records import IndexLevelRecord, PriceBarRecord, SymbolRecord
from investment_research.data.store.repositories import (
    CompanyRepository,
    EvidenceRepository,
    MarketRepository,
    PriceRepository,
    SymbolRepository,
)
from investment_research.orchestration.live_runner import run_live_pipeline


class IndiaPipelineWiringTests(unittest.TestCase):
    def test_fixture_run_reaches_all_repository_adapters_with_zero_provider_calls(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            environ = {
                "INDIA_DATA_DB_PATH": str(root / "india.sqlite"),
                "INDIA_RAW_PAYLOAD_ROOT": str(root / "raw"),
                "INVESTMENT_RESEARCH_ENABLE_INDIANAPI": "0",
            }
            with patch.dict(os.environ, environ, clear=False):
                dispose_engine()
                engine = get_engine()
                create_schema(engine)
                now = datetime.now(timezone.utc)
                SymbolRepository(engine).upsert([SymbolRecord(
                    symbol="RELIANCE", nse_symbol="RELIANCE", aliases=("RELIANCE.NS",),
                    company_name="Reliance Industries", sector="Energy", industry="Oil & Gas",
                )])
                PriceRepository(engine).upsert_bars([
                    PriceBarRecord(
                        symbol="RELIANCE", interval="1d", bar_at=now - timedelta(days=offset),
                        open=1400 + offset / 10, high=1420 + offset / 10,
                        low=1390 + offset / 10, close=1410 + offset / 10,
                        previous_close=1405 + offset / 10, volume=1_000_000 + offset,
                        source="nse_udiff_bhavcopy", ohlc_source_rank=100, volume_source_rank=100,
                        available_at=now - timedelta(days=offset) + timedelta(hours=1),
                    )
                    for offset in range(1, 401)
                ])
                stock = {
                    "companyProfile": {"mgSector": "Energy", "mgIndustry": "Oil & Gas"},
                    "stockDetailsReusableData": {"marketCap": "1950000", "pPerEBasicExcludingExtraordinaryItemsTTM": "24"},
                    "financials": [
                        {
                            "EndDate": f"{year}-03-31", "Type": "Annual", "FiscalYear": str(year),
                            "stockFinancialMap": {
                                "INC": [
                                    {"key": "TotalRevenue", "value": 900000 + (year - 2024) * 100000},
                                    {"key": "OperatingIncome", "value": 150000},
                                    {"key": "NetIncome", "value": 80000},
                                    {"key": "EBITDA", "value": 180000},
                                ],
                                "BAL": [
                                    {"key": "TotalDebt", "value": 250000}, {"key": "Cash", "value": 100000},
                                    {"key": "TotalEquity", "value": 600000}, {"key": "CurrentAssets", "value": 400000},
                                    {"key": "CurrentLiabilities", "value": 200000}, {"key": "TotalAssets", "value": 1400000},
                                    {"key": "TotalLiabilities", "value": 800000},
                                ],
                                "CAS": [
                                    {"key": "FreeCashFlow", "value": 90000},
                                    {"key": "CashfromOperatingActivities", "value": 130000},
                                    {"key": "CapitalExpenditures", "value": 40000},
                                ],
                            },
                        }
                        for year in (2024, 2025, 2026)
                    ],
                }
                bundle = parse_company(stock, symbol="RELIANCE", fetched_at=now)
                company = CompanyRepository(engine)
                company.upsert_snapshots(bundle.snapshots)
                company.upsert_financial_periods(bundle.financial_periods)
                company.upsert_shareholding(parse_historical_stats({"data": {
                    "shareholding_pattern_quarterly": {"Promoters": {"Jun 2026": 50.0}}
                }}, symbol="RELIANCE", fetched_at=now).shareholding)
                EvidenceRepository(engine).upsert(parse_evidence([{
                    "id": "call-1", "title": "Quarterly earnings call",
                    "text": "Management discussed revenue growth, profit, cash flow and debt reduction. " * 8,
                    "date": (now - timedelta(days=1)).isoformat(), "url": "https://example.test/call-1",
                }], symbol="RELIANCE", kind="transcript", fetched_at=now).records)
                MarketRepository(engine).upsert_indices([
                    record
                    for offset in range(1, 401)
                    for record in (
                        IndexLevelRecord(index_code="NIFTY 50", observed_at=now - timedelta(days=offset),
                                         value=25000 - offset, fetched_at=now, available_at=now),
                        IndexLevelRecord(index_code="INDIA VIX", observed_at=now - timedelta(days=offset),
                                         value=14 + (offset % 5) / 10, fetched_at=now, available_at=now),
                    )
                ])
                coordinator = IndiaIngestionCoordinator(
                    engine=engine,
                    settings=IndiaDataSettings(
                        indian_api_enabled=False, indian_api_base_url="https://dev.indianapi.in",
                    ),
                )
                with patch(
                    "requests.post",
                    side_effect=AssertionError("cache-only run attempted network I/O"),
                ), patch(
                    "investment_research.data.acquisition.us.market_data.MarketDataService._download_price_history",
                    side_effect=AssertionError("India model features attempted Yahoo I/O"),
                ) as yahoo_download:
                    result = run_live_pipeline(
                        ["RELIANCE"], market="INDIA", as_of_date=now.date().isoformat(),
                        refresh_data=False, include_macro=False, use_live_model_features=True,
                        save_report=False, save_manifest_snapshot=False, enable_label_stability=False,
                        db_path=root / "fundamentals.sqlite", ownership_db_path=root / "ownership.sqlite",
                        screener_import_db_path=root / "missing-screener.sqlite",
                        india_coordinator=coordinator,
                    )
                self.assertEqual(result.source_status["india_ingestion"]["provider_calls"], 0)
                yahoo_download.assert_not_called()
                self.assertTrue(any(
                    "india_live_features:" in item
                    for item in result.final_state["diagnostics"]
                ))
                self.assertEqual(result.final_state["fundamental_snapshots"][0].source_version, "indianapi_store_v1")
                self.assertEqual(len(result.final_state["text_corpus_stream"]["RELIANCE.NS"]), 1)
                self.assertIn("RELIANCE.NS", result.final_state["ownership_overlays"])
                self.assertIsNotNone(result.final_state["regime_output"])
                dispose_engine()


if __name__ == "__main__":
    unittest.main()
