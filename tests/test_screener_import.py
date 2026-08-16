"""Tests for authorized runtime imports and yfinance-primary merging."""

from __future__ import annotations

import builtins
import csv
import importlib.util
import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from investment_research.analysis.fundamental.feature_builder import build_feature_row
from investment_research.contracts.fundamentals import FundamentalSnapshot
from investment_research.data.snapshots.store import SnapshotStore
from investment_research.contracts.ownership import OwnershipSnapshot
from investment_research.analysis.ownership.signals import OwnershipRiskOverlay
from investment_research.data.ownership.store import OwnershipStore
from investment_research.data.screener_import.cli import main as screener_cli_main
from investment_research.data.imports.store import (
    ImportedShareholding,
    ScreenerImportStore,
    apply_imported_shareholding,
    merge_snapshot_with_import,
)
from investment_research.pipeline.assembly.inputs import load_fundamental_snapshots
from investment_research.pipeline.assembly.ownership import load_ownership_overlays


IMPORTED_AT = datetime(2026, 7, 22, 12, 30, tzinfo=timezone.utc)


FUNDAMENTAL_COLUMNS = [
    "ticker",
    "period_end",
    "period_type",
    "scope",
    "currency",
    "value_scale",
    "revenue",
    "net_income",
    "equity",
    "total_debt",
    "market_cap",
    "roe",
    "debt_to_equity",
    "imported_at",
]


def write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def fundamental_row(**updates):
    row = {
        "ticker": "AARTIPHARM",
        "period_end": "2026-03-31",
        "period_type": "annual",
        "scope": "consolidated",
        "currency": "INR",
        "value_scale": "crore",
        "revenue": "1,000",
        "net_income": "₹100",
        "equity": "500",
        "total_debt": "50",
        "market_cap": "2,000",
        "roe": "0.20",
        "debt_to_equity": "0.10",
        "imported_at": "1999-01-01T00:00:00Z",
    }
    row.update(updates)
    return row


def snapshot(*, populated: bool = True) -> FundamentalSnapshot:
    derived = {
        "annual_revenue": {"2025-03-31": 1_000.0} if populated else {},
        "annual_operating_income": {},
        "annual_net_income": {"2025-03-31": 100.0} if populated else {},
        "annual_ebitda": {},
        "annual_gross_profit": {},
        "annual_free_cash_flow": {},
        "annual_operating_cash_flow": {},
        "annual_total_debt": {"2025-03-31": 100.0} if populated else {},
        "annual_cash": {},
        "annual_equity": {"2025-03-31": 500.0} if populated else {},
        "annual_current_assets": {},
        "annual_current_liabilities": {},
        "annual_total_assets": {},
        "annual_total_liabilities": {},
        "annual_retained_earnings": {},
        "annual_shares_outstanding": {},
        "annual_capex": {},
        "annual_dividends_paid": {},
        "annual_stock_repurchases": {},
        "annual_stock_issuance": {},
        "latest_revenue": 1_000.0 if populated else None,
        "latest_operating_income": None,
        "latest_net_income": 100.0 if populated else None,
        "latest_ebitda": None,
        "latest_free_cash_flow": None,
        "latest_operating_cash_flow": None,
        "latest_total_debt": 100.0 if populated else None,
        "latest_cash": None,
        "latest_equity": 500.0 if populated else None,
        "latest_current_assets": None,
        "latest_current_liabilities": None,
        "latest_total_assets": None,
        "market_cap": 1_000.0 if populated else None,
        "pe_ratio_fallback": None,
        "pb_ratio_fallback": None,
    }
    return FundamentalSnapshot(
        ticker="AARTIPHARM.NS",
        market="INDIA",
        currency="INR",
        sector="Healthcare",
        industry="Pharmaceuticals",
        as_of_date="2026-07-22",
        fiscal_period_end="2025-03-31",
        raw_statements={},
        derived_metrics=derived,
        missing_fields=[key for key, value in derived.items() if value is None],
        eligibility_status="INCOMPLETE",
        eligibility_reasons=[],
        source_freshness={},
        source_version="yfinance",
        data_quality_score=50.0,
    )


class ScreenerImportParsingTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.store = ScreenerImportStore(self.root / "imports.sqlite")

    def tearDown(self):
        self.tempdir.cleanup()

    def test_csv_scaling_consolidated_precedence_hash_and_import_time_gating(self):
        path = self.root / "fundamentals.csv"
        write_csv(
            path,
            [
                fundamental_row(scope="standalone", revenue="800"),
                fundamental_row(scope="consolidated", revenue="1,000"),
            ],
            FUNDAMENTAL_COLUMNS,
        )
        result = self.store.import_csv(path, kind="fundamentals", imported_at=IMPORTED_AT)
        self.assertEqual(result["fundamentals"], 2)
        self.assertEqual(len(result["source_hash"]), 64)
        self.assertEqual(self.store.fundamental_history("AARTIPHARM.NS", "2026-07-21"), [])
        history = self.store.fundamental_history("AARTIPHARM.NS", "2026-07-22")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].scope, "consolidated")
        self.assertEqual(history[0].values["revenue"], 10_000_000_000.0)
        self.assertEqual(history[0].imported_at, IMPORTED_AT)
        repeated = self.store.import_csv(path, kind="fundamentals", imported_at=datetime(2026, 7, 23, tzinfo=timezone.utc))
        self.assertTrue(repeated["idempotent"])
        self.assertEqual(repeated["imported_at"], IMPORTED_AT.isoformat())

    def test_shareholding_percentages_and_pit_availability(self):
        path = self.root / "shareholding.csv"
        columns = ["ticker", "as_of_date", "promoter_pct", "pledge_pct", "fii_pct", "dii_pct", "mf_pct", "public_pct", "imported_at"]
        write_csv(
            path,
            [{
                "ticker": "AARTIPHARM",
                "as_of_date": "2026-06-30",
                "promoter_pct": "51.5",
                "pledge_pct": "0",
                "fii_pct": "12",
                "dii_pct": "8",
                "mf_pct": "4",
                "public_pct": "28.5",
                "imported_at": "2000-01-01",
            }],
            columns,
        )
        self.store.import_csv(path, kind="shareholding", imported_at=IMPORTED_AT)
        self.assertIsNone(self.store.latest_shareholding("AARTIPHARM.NS", "2026-07-21"))
        latest = self.store.latest_shareholding("AARTIPHARM.NS", "2026-07-22")
        self.assertEqual(latest.values["promoter_pct"], 51.5)
        self.assertEqual(latest.imported_at, IMPORTED_AT)

    def test_malformed_future_invalid_percentage_and_conflicting_duplicates_reject_atomically(self):
        invalid_rows = [
            ([fundamental_row(period_end="2027-01-01")], FUNDAMENTAL_COLUMNS, "future"),
            ([fundamental_row(currency="rupees")], FUNDAMENTAL_COLUMNS, "three-letter"),
            ([fundamental_row(value_scale="zero")], FUNDAMENTAL_COLUMNS, "numeric"),
            (
                [fundamental_row(revenue="100"), fundamental_row(revenue="200")],
                FUNDAMENTAL_COLUMNS,
                "conflicting",
            ),
        ]
        for index, (rows, columns, error) in enumerate(invalid_rows):
            path = self.root / f"invalid-{index}.csv"
            write_csv(path, rows, columns)
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                self.store.import_csv(path, kind="fundamentals", imported_at=IMPORTED_AT)
        self.assertEqual(self.store.status()["fundamental_rows"], 0)

        share = self.root / "bad-share.csv"
        write_csv(
            share,
            [{"ticker": "AAA", "as_of_date": "2026-01-01", "promoter_pct": "101"}],
            ["ticker", "as_of_date", "promoter_pct"],
        )
        with self.assertRaisesRegex(ValueError, "between 0 and 100"):
            self.store.import_csv(share, kind="shareholding", imported_at=IMPORTED_AT)

    @unittest.skipUnless(importlib.util.find_spec("openpyxl"), "openpyxl is optional")
    def test_xlsx_canonical_sheets(self):
        import pandas as pd

        path = self.root / "authorized.xlsx"
        with pd.ExcelWriter(path, engine="openpyxl") as writer:
            pd.DataFrame([fundamental_row()]).to_excel(writer, sheet_name="fundamentals", index=False)
            pd.DataFrame([{"ticker": "AARTIPHARM", "as_of_date": "2026-06-30", "promoter_pct": 50}]).to_excel(
                writer, sheet_name="shareholding", index=False
            )
        result = self.store.import_xlsx(path, imported_at=IMPORTED_AT)
        self.assertEqual(result["fundamentals"], 1)
        self.assertEqual(result["shareholding"], 1)

    def test_xlsx_missing_optional_dependency_has_precise_error(self):
        original_import = builtins.__import__

        def blocked_import(name, *args, **kwargs):
            if name == "openpyxl":
                raise ImportError("blocked")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=blocked_import):
            with self.assertRaisesRegex(RuntimeError, "optional openpyxl"):
                self.store.import_xlsx(self.root / "missing.xlsx")

    def test_cli_json_and_exit_codes(self):
        path = self.root / "fundamentals.csv"
        write_csv(path, [fundamental_row()], FUNDAMENTAL_COLUMNS)
        output = io.StringIO()
        with redirect_stdout(output):
            code = screener_cli_main(
                ["--db", str(self.root / "cli.sqlite"), "import", str(path), "--kind", "fundamentals"]
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "ok")
        failure = io.StringIO()
        with redirect_stdout(failure):
            failure_code = screener_cli_main(
                ["--db", str(self.root / "cli.sqlite"), "import", str(path)]
            )
        self.assertEqual(failure_code, 1)


class ScreenerRuntimeMergeTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = TemporaryDirectory()
        self.root = Path(self.tempdir.name)

    def tearDown(self):
        self.tempdir.cleanup()

    def _store_with(self, row: dict) -> ScreenerImportStore:
        path = self.root / f"input-{len(list(self.root.glob('input-*.csv')))}.csv"
        write_csv(path, [row], FUNDAMENTAL_COLUMNS)
        store = ScreenerImportStore(self.root / f"store-{path.stem}.sqlite")
        store.import_csv(path, kind="fundamentals", imported_at=IMPORTED_AT)
        return store

    def test_yfinance_values_win_and_large_differences_emit_diagnostics(self):
        store = self._store_with(fundamental_row(value_scale="unit", revenue="5000", net_income="500", equity="1000", total_debt="500", market_cap="5000", roe="0.5", debt_to_equity="0.5"))
        primary = snapshot(populated=True)
        merged, diagnostics = merge_snapshot_with_import(primary, store)
        self.assertEqual(merged.derived_metrics["latest_revenue"], 1_000.0)
        self.assertEqual(merged.derived_metrics["market_cap"], 1_000.0)
        self.assertEqual(merged.source_version, "yfinance+screener_import_fallback")
        self.assertTrue(any("market_cap" in item for item in diagnostics))
        self.assertTrue(any("roe" in item for item in diagnostics))
        self.assertTrue(any("debt_to_equity" in item for item in diagnostics))

    def test_missing_statements_fill_and_direct_ratios_are_only_last_resort(self):
        store = self._store_with(fundamental_row(value_scale="unit", revenue="1000", net_income="100", equity="500", total_debt="50", market_cap="2000", roe="0.9", debt_to_equity="0.9"))
        merged, _ = merge_snapshot_with_import(snapshot(populated=False), store)
        self.assertEqual(merged.derived_metrics["latest_net_income"], 100.0)
        self.assertEqual(merged.derived_metrics["latest_equity"], 500.0)
        self.assertNotIn("roe_fallback", merged.derived_metrics)
        features = build_feature_row(merged)
        self.assertAlmostEqual(features["roe"], 0.2)
        self.assertAlmostEqual(features["debt_to_equity"], 0.1)

        ratio_only = fundamental_row(
            value_scale="unit",
            revenue="",
            net_income="",
            equity="",
            total_debt="",
            market_cap="",
            roe="0.3",
            debt_to_equity="0.4",
        )
        ratio_store = self._store_with(ratio_only)
        ratio_merged, _ = merge_snapshot_with_import(snapshot(populated=False), ratio_store)
        ratio_features = build_feature_row(ratio_merged)
        self.assertEqual(ratio_features["roe"], 0.3)
        self.assertEqual(ratio_features["debt_to_equity"], 0.4)

    def test_complete_three_year_import_recalculates_runtime_eligibility(self):
        path = self.root / "complete-runtime.csv"
        columns = [
            "ticker", "period_end", "period_type", "scope", "currency", "value_scale",
            "revenue", "operating_income", "net_income", "free_cash_flow",
            "operating_cash_flow", "total_debt", "cash", "equity",
            "current_assets", "current_liabilities", "market_cap",
        ]
        rows = []
        for year, revenue in ((2024, 800), (2025, 900), (2026, 1000)):
            rows.append(
                {
                    "ticker": "AARTIPHARM",
                    "period_end": f"{year}-03-31",
                    "period_type": "annual",
                    "scope": "consolidated",
                    "currency": "INR",
                    "value_scale": "unit",
                    "revenue": revenue,
                    "operating_income": 150,
                    "net_income": 100,
                    "free_cash_flow": 90,
                    "operating_cash_flow": 110,
                    "total_debt": 50,
                    "cash": 30,
                    "equity": 500,
                    "current_assets": 300,
                    "current_liabilities": 150,
                    "market_cap": 2000,
                }
            )
        write_csv(path, rows, columns)
        store = ScreenerImportStore(self.root / "complete-runtime.sqlite")
        store.import_csv(path, kind="fundamentals", imported_at=IMPORTED_AT)
        merged, _ = merge_snapshot_with_import(snapshot(populated=False), store)
        self.assertEqual(merged.eligibility_status, "ELIGIBLE")
        self.assertEqual(merged.eligibility_reasons, [])
        self.assertEqual(merged.fiscal_period_end, "2026-03-31")
        self.assertEqual(build_feature_row(merged)["eligibility_status"], "ELIGIBLE")

    def test_imported_shareholding_only_fills_when_official_snapshot_absent(self):
        imported = ImportedShareholding(
            ticker="AARTIPHARM.NS",
            as_of_date="2026-06-30",
            values={"promoter_pct": 51.0, "promoter_pledged_pct": 2.0},
            imported_at=IMPORTED_AT,
            source_hash="a" * 64,
        )
        empty = OwnershipRiskOverlay(ticker="AARTIPHARM.NS", decision_date="2026-07-22")
        fallback = apply_imported_shareholding(empty, imported)
        self.assertEqual(fallback.promoter_pct, 51.0)
        self.assertEqual(fallback.latest_filing_date, "2026-07-22")

        official = OwnershipRiskOverlay(
            ticker="AARTIPHARM.NS",
            decision_date="2026-07-22",
            latest_as_of_date="2026-03-31",
            latest_filing_date="2026-04-15",
            promoter_pct=60.0,
        )
        retained = apply_imported_shareholding(official, imported)
        self.assertEqual(retained.promoter_pct, 60.0)
        self.assertEqual(retained.latest_filing_date, "2026-04-15")

    def test_live_runtime_loaders_use_import_fallback_without_overwriting_official_ownership(self):
        import_db = self.root / "runtime-import.sqlite"
        import_store = ScreenerImportStore(import_db)
        fundamentals_path = self.root / "runtime-fundamentals.csv"
        write_csv(
            fundamentals_path,
            [fundamental_row(value_scale="unit", revenue="1000", net_income="100", equity="500")],
            FUNDAMENTAL_COLUMNS,
        )
        import_store.import_csv(fundamentals_path, kind="fundamentals", imported_at=IMPORTED_AT)
        shareholding_path = self.root / "runtime-shareholding.csv"
        write_csv(
            shareholding_path,
            [{"ticker": "AARTIPHARM", "as_of_date": "2026-06-30", "promoter_pct": "51", "pledge_pct": "2"}],
            ["ticker", "as_of_date", "promoter_pct", "pledge_pct"],
        )
        import_store.import_csv(shareholding_path, kind="shareholding", imported_at=IMPORTED_AT)

        snapshot_db = self.root / "snapshots.sqlite"
        SnapshotStore(str(snapshot_db)).save_snapshot(snapshot(populated=False))
        snapshots, statuses, errors = load_fundamental_snapshots(
            ["AARTIPHARM.NS"],
            market="INDIA",
            db_path=snapshot_db,
            refresh_data=False,
            screener_import_db_path=import_db,
        )
        self.assertEqual(errors, {})
        self.assertEqual(snapshots[0].derived_metrics["latest_net_income"], 100.0)
        self.assertIn("screener_import_fallback", statuses["AARTIPHARM.NS"])

        ownership_db = self.root / "ownership.sqlite"
        overlays, ownership_status = load_ownership_overlays(
            ["AARTIPHARM.NS"],
            as_of_date="2026-07-22",
            db_path=ownership_db,
            screener_import_db_path=import_db,
        )
        self.assertEqual(overlays["AARTIPHARM.NS"].promoter_pct, 51.0)
        self.assertIn("screener_import_fallback", ownership_status["AARTIPHARM.NS"])

        official_store = OwnershipStore(ownership_db)
        official_store.save(
            OwnershipSnapshot(
                ticker="AARTIPHARM.NS",
                market="INDIA",
                as_of_date="2026-06-30",
                filing_date="2026-07-15",
                promoter_pct=60.0,
                promoter_pledged_pct=0.0,
                source="NSE",
                source_document_url="https://nseindia.com/official",
            )
        )
        official_overlays, official_status = load_ownership_overlays(
            ["AARTIPHARM.NS"],
            as_of_date="2026-07-22",
            db_path=ownership_db,
            screener_import_db_path=import_db,
        )
        self.assertEqual(official_overlays["AARTIPHARM.NS"].promoter_pct, 60.0)
        self.assertNotIn("screener_import_fallback", official_status["AARTIPHARM.NS"])


if __name__ == "__main__":
    unittest.main()
