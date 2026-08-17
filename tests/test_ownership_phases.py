"""PIT, parser, store, and runtime-overlay tests for ownership Phases 2–3."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from investment_research.data.ownership.india.nse import (
    parse_insider_rows,
    parse_large_deals,
    parse_shareholding_rows,
)
from investment_research.contracts.ownership import (
    DealEvent,
    InsiderTransaction,
    OwnershipSnapshot,
)
from investment_research.analysis.ownership.signals import build_ownership_overlay
from investment_research.contracts.ownership import OwnershipRiskOverlay
from investment_research.data.ownership.store import OwnershipStore
from investment_research.data.ownership.us.sec_edgar import (
    parse_13f_information_table,
    parse_form4_xml,
)
from investment_research.scoring.rules import combine_signals
from investment_research.reporting.render.markdown import render_report
from investment_research.data.ingestion.ownership_refresh import refresh_india_ownership_data

from tests.test_combiner_rules import make_fundamental


class OwnershipSchemaTests(unittest.TestCase):
    def test_snapshot_keeps_as_of_and_filing_dates_separate(self):
        snapshot = OwnershipSnapshot(
            ticker="reliance.ns",
            market="india",
            as_of_date="2025-03-31",
            filing_date="2025-04-21",
            promoter_pct=50.0,
            promoter_pledged_pct=2.5,
            source="nse",
        )
        self.assertEqual(snapshot.ticker, "RELIANCE.NS")
        self.assertEqual(snapshot.as_of_date, "2025-03-31")
        self.assertEqual(snapshot.filing_date, "2025-04-21")

    def test_snapshot_rejects_lookahead_and_invalid_percentages(self):
        with self.assertRaisesRegex(ValueError, "filing_date"):
            OwnershipSnapshot("AAA.NS", "INDIA", "2025-03-31", "2025-03-01")
        with self.assertRaisesRegex(ValueError, "between 0 and 100"):
            OwnershipSnapshot("AAA.NS", "INDIA", "2025-03-31", "2025-04-01", promoter_pct=101)

    def test_deal_requires_explicit_valid_side_and_positive_quantity(self):
        with self.assertRaisesRegex(ValueError, "BUY or SELL"):
            DealEvent("1", "AAA.NS", "2025-01-01", "Client", "UNKNOWN", 10, 5, "BULK")
        with self.assertRaisesRegex(ValueError, "positive"):
            DealEvent("1", "AAA.NS", "2025-01-01", "Client", "BUY", 0, 5, "BULK")


class OwnershipStorePITTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = OwnershipStore(Path(self.tempdir.name) / "ownership.sqlite")

    def tearDown(self):
        self.tempdir.cleanup()

    def test_latest_snapshot_is_gated_by_filing_date_not_quarter_end(self):
        self.store.save_many(
            [
                OwnershipSnapshot("AAA.NS", "INDIA", "2024-12-31", "2025-01-20", promoter_pct=51),
                OwnershipSnapshot("AAA.NS", "INDIA", "2025-03-31", "2025-04-20", promoter_pct=49),
            ]
        )

        before_filing = self.store.latest_ownership("AAA.NS", "2025-04-01")
        after_filing = self.store.latest_ownership("AAA.NS", "2025-04-21")

        self.assertEqual(before_filing.as_of_date, "2024-12-31")
        self.assertEqual(after_filing.as_of_date, "2025-03-31")

    def test_recent_event_queries_exclude_future_and_out_of_window_rows(self):
        self.store.save_many(
            [
                DealEvent("old", "AAA.NS", "2025-01-01", "A", "BUY", 10, 5, "BULK"),
                DealEvent("current", "AAA.NS", "2025-03-20", "B", "SELL", 20, 5, "BLOCK"),
                DealEvent("future", "AAA.NS", "2025-04-02", "C", "BUY", 30, 5, "BULK"),
            ]
        )
        self.assertEqual(
            [event.source_id for event in self.store.recent_deals("AAA.NS", "2025-03-31")],
            ["current"],
        )

    def test_coverage_status_is_point_in_time_and_reports_missing_tickers(self):
        self.store.save_many(
            [
                OwnershipSnapshot("AAA.NS", "INDIA", "2025-03-31", "2025-04-20", promoter_pct=49),
                OwnershipSnapshot("AAA.NS", "INDIA", "2025-06-30", "2025-07-20", promoter_pct=48),
            ]
        )

        status = self.store.coverage_status(
            "2025-04-30",
            tickers=["AAA.NS", "MISSING.NS"],
        )

        self.assertEqual(status["tables"]["ownership_snapshots"]["record_count"], 1)
        self.assertTrue(status["requested_tickers"]["AAA.NS"]["has_any_evidence"])
        self.assertFalse(status["requested_tickers"]["MISSING.NS"]["has_any_evidence"])


class OwnershipLiveRefreshTests(unittest.TestCase):
    def test_historical_decision_date_never_calls_current_nse_endpoints(self):
        class ExplodingFetcher:
            def __getattr__(self, name):
                raise AssertionError(f"historical refresh touched {name}")

        statuses = refresh_india_ownership_data(
            ["RELIANCE.NS"],
            as_of_date="2025-04-30",
            db_path="/unused/historical.sqlite",
            fetcher=ExplodingFetcher(),
        )
        self.assertIn("refresh_skipped:historical", statuses["RELIANCE.NS"])

    def test_current_refresh_fetches_marketwide_events_once_and_persists_records(self):
        class FakeFetcher:
            def __init__(self):
                self.store = None
                self.deal_calls = 0
                self.insider_calls = 0
                self.shareholding_calls = []

            def fetch_deals(self):
                self.deal_calls += 1
                records = [
                    DealEvent(
                        "deal",
                        "RELIANCE.NS",
                        date.today().isoformat(),
                        "Fund",
                        "BUY",
                        100,
                        10,
                        "BULK",
                    )
                ]
                self.store.save_many(records)
                return records

            def fetch_insider_trades(self, *, start, end):
                self.insider_calls += 1
                records = [
                    InsiderTransaction(
                        "insider",
                        "RELIANCE.NS",
                        end,
                        end,
                        "Promoter",
                        "Promoters",
                        "P",
                        50,
                        "A",
                    )
                ]
                self.store.save_many(records)
                return records

            def fetch_shareholding(self, *, ticker):
                self.shareholding_calls.append(ticker)
                records = [
                    OwnershipSnapshot(
                        ticker,
                        "INDIA",
                        date.today().isoformat(),
                        date.today().isoformat(),
                        promoter_pct=50,
                    )
                ]
                self.store.save_many(records)
                return records

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "ownership.sqlite"
            fetcher = FakeFetcher()
            statuses = refresh_india_ownership_data(
                ["RELIANCE.NS", "TCS.NS"],
                as_of_date=date.today().isoformat(),
                db_path=db_path,
                fetcher=fetcher,
            )
            store = OwnershipStore(db_path)
            overlay = build_ownership_overlay(
                store,
                "RELIANCE.NS",
                date.today().isoformat(),
            )

        self.assertEqual(fetcher.deal_calls, 1)
        self.assertEqual(fetcher.insider_calls, 1)
        self.assertEqual(fetcher.shareholding_calls, ["RELIANCE.NS", "TCS.NS"])
        self.assertIn("nse_deals=1", statuses["RELIANCE.NS"])
        self.assertIn("nse_insider=1", statuses["RELIANCE.NS"])
        self.assertTrue(overlay.has_evidence)


class OfficialDocumentParserTests(unittest.TestCase):
    FORM4 = """
    <ownershipDocument>
      <issuer><issuerTradingSymbol>AAA</issuerTradingSymbol></issuer>
      <reportingOwner>
        <reportingOwnerId><rptOwnerName>Jane Doe</rptOwnerName></reportingOwnerId>
        <reportingOwnerRelationship><isDirector>1</isDirector></reportingOwnerRelationship>
      </reportingOwner>
      <nonDerivativeTable>
        <nonDerivativeTransaction>
          <transactionDate><value>2025-04-01</value></transactionDate>
          <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
          <transactionAmounts>
            <transactionShares><value>1,000</value></transactionShares>
            <transactionPricePerShare><value>12.50</value></transactionPricePerShare>
            <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
          </transactionAmounts>
          <postTransactionAmounts><sharesOwnedFollowingTransaction><value>5000</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
        </nonDerivativeTransaction>
        <nonDerivativeTransaction>
          <transactionDate><value>2025-04-02</value></transactionDate>
          <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
          <transactionAmounts>
            <transactionShares><value>250</value></transactionShares>
            <transactionPricePerShare><value>13</value></transactionPricePerShare>
            <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
          </transactionAmounts>
        </nonDerivativeTransaction>
      </nonDerivativeTable>
    </ownershipDocument>
    """

    def test_form4_parser_maps_transactions_and_signed_direction(self):
        records = parse_form4_xml(
            self.FORM4,
            filing_date="2025-04-03",
            source_url="https://www.sec.gov/form4.xml",
            accession_number="abc",
            expected_ticker="AAA",
        )
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].signed_shares, 1000)
        self.assertEqual(records[1].signed_shares, -250)
        self.assertEqual(records[0].role, "Director")

    def test_form4_rejects_malformed_xml_and_ticker_mismatch(self):
        with self.assertRaisesRegex(ValueError, "Invalid Form 4"):
            parse_form4_xml("<broken", filing_date="2025-01-01", source_url="x")
        with self.assertRaisesRegex(ValueError, "ticker mismatch"):
            parse_form4_xml(
                self.FORM4,
                filing_date="2025-04-03",
                source_url="x",
                expected_ticker="BBB",
            )

    def test_13f_parser_requires_explicit_cusip_mapping(self):
        xml = """
        <informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
          <infoTable><nameOfIssuer>Alpha</nameOfIssuer><cusip>000000001</cusip><value>25</value><shrsOrPrnAmt><sshPrnamt>100</sshPrnamt></shrsOrPrnAmt></infoTable>
          <infoTable><nameOfIssuer>Unknown</nameOfIssuer><cusip>999999999</cusip><value>50</value><shrsOrPrnAmt><sshPrnamt>200</sshPrnamt></shrsOrPrnAmt></infoTable>
        </informationTable>
        """
        records = parse_13f_information_table(
            xml,
            filing_date="2025-05-15",
            as_of_date="2025-03-31",
            institution_name="Manager",
            manager_cik="123",
            source_url="https://www.sec.gov/13f.xml",
            cusip_to_ticker={"000000001": "AAA"},
        )
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].ticker, "AAA")
        self.assertEqual(records[0].value_usd, 25_000)


class NseParserTests(unittest.TestCase):
    def test_large_deal_parser_handles_bulk_and_block_and_skips_bad_rows(self):
        events = parse_large_deals(
            {
                "bulk_deals": [
                    {"date": "20-Mar-2025", "symbol": "AAA", "clientName": "Fund A", "buySell": "BUY", "qty": "1,000", "watp": "50.5"},
                    {"date": "bad", "symbol": "AAA", "clientName": "Bad", "buySell": "BUY", "qty": "1", "watp": "5"},
                ],
                "BLOCK_DEALS_DATA": [
                    {"tradeDate": "21-03-2025", "SYMBOL": "BBB", "client": "Fund B", "side": "S", "quantity": 500, "price": 20},
                ],
            }
        )
        self.assertEqual(len(events), 2)
        self.assertEqual({event.deal_type for event in events}, {"BULK", "BLOCK"})
        self.assertEqual({event.ticker for event in events}, {"AAA.NS", "BBB.NS"})

    def test_shareholding_parser_preserves_submission_date(self):
        records = parse_shareholding_rows(
            {
                "data": [
                    {
                        "asOnDate": "31-Mar-2025",
                        "submissionDate": "21-Apr-2025",
                        "promoterAndPromoterGroup": "50.25",
                        "publicShareholding": "49.75",
                        "promoterPledgedPct": "4.5",
                        "xbrlFile": "/filing.xml",
                    }
                ]
            },
            ticker="RELIANCE",
        )
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].as_of_date, "2025-03-31")
        self.assertEqual(records[0].filing_date, "2025-04-21")
        self.assertEqual(records[0].promoter_pledged_pct, 4.5)

    def test_insider_parser_scores_only_explicit_market_purchase_and_sale(self):
        records = parse_insider_rows(
            {
                "data": [
                    {
                        "symbol": "RELIANCE",
                        "acqName": "Promoter A",
                        "personCategory": "Promoters",
                        "secAcq": "100",
                        "secVal": "5,000",
                        "tdpTransactionType": "Buy",
                        "acqMode": "Market Purchase",
                        "afterAcqSharesNo": "1,100",
                        "acqtoDt": "20-Apr-2025",
                        "date": "22-Apr-2025 10:30:00",
                        "xbrl": "/filing-a.xml",
                    },
                    {
                        "symbol": "RELIANCE",
                        "acqName": "Promoter B",
                        "personCategory": "Promoter Group",
                        "secAcq": "40",
                        "secVal": "2,400",
                        "tdpTransactionType": "Sell",
                        "acqMode": "Market Sale",
                        "acqtoDt": "21-Apr-2025",
                        "date": "23-Apr-2025",
                    },
                    {
                        "symbol": "RELIANCE",
                        "acqName": "Family Trust",
                        "personCategory": "Promoter Group",
                        "secAcq": "25",
                        "tdpTransactionType": "Buy",
                        "acqMode": "Gift",
                        "acqtoDt": "21-Apr-2025",
                        "date": "23-Apr-2025",
                    },
                    {
                        "symbol": "TCS",
                        "acqName": "Other Company",
                        "secAcq": "10",
                        "acqMode": "Market Purchase",
                        "acqtoDt": "21-Apr-2025",
                        "date": "23-Apr-2025",
                    },
                ]
            },
            ticker="RELIANCE.NS",
        )

        self.assertEqual(len(records), 3)
        self.assertEqual([record.transaction_code for record in records], ["P", "S", "O"])
        self.assertEqual([record.signed_shares for record in records], [100, -40, 25])
        self.assertEqual(records[0].price, 50)
        self.assertEqual(records[0].filing_date, "2025-04-22")
        self.assertTrue(records[0].source_document_url.endswith("/filing-a.xml"))


class OwnershipOverlayTests(unittest.TestCase):
    def test_overlay_uses_only_available_filings_and_directional_form4_codes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = OwnershipStore(Path(tmpdir) / "ownership.sqlite")
            store.save_many(
                [
                    OwnershipSnapshot("AAA.NS", "INDIA", "2024-12-31", "2025-01-20", promoter_pct=52, promoter_pledged_pct=10),
                    OwnershipSnapshot("AAA.NS", "INDIA", "2025-03-31", "2025-04-20", promoter_pct=49, promoter_pledged_pct=22),
                    OwnershipSnapshot("AAA.NS", "INDIA", "2025-06-30", "2025-07-20", promoter_pct=48, promoter_pledged_pct=30),
                    DealEvent("buy", "AAA.NS", "2025-04-15", "Fund A", "BUY", 100, 10, "BULK"),
                    DealEvent("sell", "AAA.NS", "2025-04-16", "Fund B", "SELL", 40, 10, "BLOCK"),
                    InsiderTransaction("p", "AAA.NS", "2025-04-10", "2025-04-11", "Jane", "Director", "P", 50, "A"),
                    InsiderTransaction("m", "AAA.NS", "2025-04-12", "2025-04-13", "Jane", "Director", "M", 500, "A"),
                ]
            )

            overlay = build_ownership_overlay(store, "AAA.NS", "2025-04-30")

        self.assertEqual(overlay.latest_as_of_date, "2025-03-31")
        self.assertEqual(overlay.promoter_holding_change_qoq, -3)
        self.assertEqual(overlay.promoter_pledge_change_qoq, 12)
        self.assertEqual(overlay.net_bulk_deal_flow_30d, 60)
        self.assertEqual(overlay.insider_net_buy_90d, 50)
        self.assertEqual(overlay.insider_transaction_count_90d, 1)

    def test_high_pledge_reduces_score_but_unvalidated_holding_direction_is_not_scored(self):
        pledge_overlay = OwnershipRiskOverlay(
            ticker="AAA.NS",
            decision_date="2025-04-30",
            promoter_pledge_pct=55,
        )
        pledge_decision = combine_signals(
            make_fundamental("AAA.NS", alpha_score=70, confidence="high"),
            None,
            None,
            pledge_overlay,
            investment_horizon="long_term",
        )
        self.assertEqual(pledge_decision.combined_score, 60)
        self.assertEqual(pledge_decision.adjusted_confidence, "low")
        self.assertEqual(pledge_decision.confidence_assessment.label, "low")
        self.assertTrue(any("critically high" in item for item in pledge_decision.risk_warnings))

        holding_overlay = OwnershipRiskOverlay(
            ticker="AAA.NS",
            decision_date="2025-04-30",
            promoter_holding_change_qoq=3,
        )
        holding_decision = combine_signals(
            make_fundamental("AAA.NS", alpha_score=70, confidence="high"),
            None,
            None,
            holding_overlay,
            investment_horizon="long_term",
        )
        self.assertEqual(holding_decision.combined_score, 70)
        self.assertTrue(any("not scored" in item for item in holding_decision.risk_warnings))

    def test_report_lists_unavailable_ownership_for_each_requested_ticker(self):
        report = render_report(
            {
                "run_id": "ownership-coverage",
                "as_of_date": "2025-04-30",
                "horizon": "long_term",
                "tickers": ["AAA.NS", "BBB.NS"],
                "ownership_overlays": {},
                "ownership_status": {
                    "AAA.NS": "unavailable:no_filed_or_recent_evidence_by_2025-04-30",
                    "BBB.NS": "unavailable:no_filed_or_recent_evidence_by_2025-04-30",
                },
            }
        )

        self.assertIn("| AAA.NS | unavailable:no_filed_or_recent_evidence", report)
        self.assertIn("| BBB.NS | unavailable:no_filed_or_recent_evidence", report)
        self.assertIn("ownership made no score adjustment", report)


if __name__ == "__main__":
    unittest.main()
