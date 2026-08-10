"""Tests for the quarterly (TTM) interim overlay — tier 2 of the data ladder."""

from __future__ import annotations

import pytest

from investment_research.data.fundamental.interim_overlay import (
    BASIS_ANNUAL,
    BASIS_INTERIM,
    SOURCE_POINT,
    SOURCE_TTM,
    TIER_INTERIM,
    build_interim_overlay,
    annual_provenance,
    statement_age_days,
)


def _quarterly_income(periods_and_revenue):
    return {
        period: {"Total Revenue": revenue, "Net Income": revenue * 0.2}
        for period, revenue in periods_and_revenue
    }


def _quarterly_balance(periods_and_equity):
    return {
        period: {
            "Stockholders Equity": equity,
            "Total Debt": equity * 0.5,
            "Total Assets": equity * 3.0,
        }
        for period, equity in periods_and_equity
    }


FOUR_QUARTERS = [
    ("2026-06-30", 100.0),
    ("2026-03-31", 90.0),
    ("2025-12-31", 80.0),
    ("2025-09-30", 70.0),
]


class TestFlowFields:
    def test_ttm_sums_exactly_four_quarters(self):
        overlay = build_interim_overlay(
            quarterly_income=_quarterly_income(FOUR_QUARTERS),
            quarterly_balance={},
            quarterly_cash={},
            annual_period_end="2025-03-31",
            as_of_date="2026-07-25",
        )
        assert overlay.applied is True
        assert overlay.values["latest_revenue"] == pytest.approx(340.0)
        assert overlay.provenance["latest_revenue"].source == SOURCE_TTM
        assert overlay.provenance["latest_revenue"].periods_used == 4

    def test_five_quarters_still_uses_only_the_newest_four(self):
        overlay = build_interim_overlay(
            quarterly_income=_quarterly_income(FOUR_QUARTERS + [("2025-06-30", 999.0)]),
            quarterly_balance={},
            quarterly_cash={},
            annual_period_end="2025-03-31",
            as_of_date="2026-07-25",
        )
        assert overlay.values["latest_revenue"] == pytest.approx(340.0)

    def test_partial_ttm_is_refused_rather_than_annualised(self):
        overlay = build_interim_overlay(
            quarterly_income=_quarterly_income(FOUR_QUARTERS[:3]),
            quarterly_balance=_quarterly_balance([("2026-06-30", 500.0)]),
            quarterly_cash={},
            annual_period_end="2025-03-31",
            as_of_date="2026-07-25",
        )
        # Stock fields still overlay; the incomplete flow field must not.
        assert "latest_revenue" not in overlay.values
        assert overlay.values["latest_equity"] == pytest.approx(500.0)
        assert any("needs 4" in note for note in overlay.diagnostics)


class TestStockFields:
    def test_balance_sheet_items_are_point_in_time_not_summed(self):
        overlay = build_interim_overlay(
            quarterly_income={},
            quarterly_balance=_quarterly_balance(
                [("2026-06-30", 500.0), ("2026-03-31", 400.0)]
            ),
            quarterly_cash={},
            annual_period_end="2025-03-31",
            as_of_date="2026-07-25",
        )
        assert overlay.values["latest_equity"] == pytest.approx(500.0)
        assert overlay.values["latest_total_debt"] == pytest.approx(250.0)
        assert overlay.provenance["latest_equity"].source == SOURCE_POINT
        assert overlay.provenance["latest_equity"].periods_used == 1


class TestGuards:
    def test_no_look_ahead_when_reporting_lag_is_enforced(self):
        """A quarter not yet publishable at the decision date must be ignored."""
        overlay = build_interim_overlay(
            quarterly_income=_quarterly_income(FOUR_QUARTERS),
            quarterly_balance=_quarterly_balance([("2026-06-30", 500.0)]),
            quarterly_cash={},
            annual_period_end="2025-03-31",
            as_of_date="2026-07-25",
            reporting_lag_days=45,  # 2026-06-30 + 45d = 2026-08-14 > as_of
        )
        for record in overlay.provenance.values():
            assert record.period_end != "2026-06-30"

    def test_marginal_freshness_gain_keeps_the_annual_basis(self):
        """Prevents the basis oscillating when the two views are near-identical."""
        overlay = build_interim_overlay(
            quarterly_income=_quarterly_income(FOUR_QUARTERS),
            quarterly_balance={},
            quarterly_cash={},
            annual_period_end="2026-06-01",  # only 29 days older than the quarter
            as_of_date="2026-07-25",
        )
        assert overlay.applied is False
        assert overlay.basis == BASIS_ANNUAL

    def test_current_audited_annual_is_not_displaced(self):
        """RELIANCE/TCS case: a 116-day-old annual keeps the basis.

        Audited figures are stronger evidence, so a fresher-but-unaudited view
        must not push a still-current annual statement onto a weaker basis.
        """
        overlay = build_interim_overlay(
            quarterly_income=_quarterly_income(FOUR_QUARTERS),
            quarterly_balance=_quarterly_balance([("2026-06-30", 500.0)]),
            quarterly_cash={},
            annual_period_end="2026-03-31",  # 116 days old at as_of
            as_of_date="2026-07-25",
        )
        assert overlay.applied is False
        assert overlay.basis == BASIS_ANNUAL
        # Values are still returned so the caller can gap-fill missing fields.
        assert overlay.values["latest_revenue"] == pytest.approx(340.0)
        assert any("still current" in note for note in overlay.diagnostics)

    def test_no_quarterly_data_keeps_the_annual_basis(self):
        overlay = build_interim_overlay(
            quarterly_income={},
            quarterly_balance={},
            quarterly_cash={},
            annual_period_end="2025-03-31",
            as_of_date="2026-07-25",
        )
        assert overlay.applied is False
        assert overlay.values == {}

    def test_unparseable_as_of_date_is_safe(self):
        overlay = build_interim_overlay(
            quarterly_income=_quarterly_income(FOUR_QUARTERS),
            quarterly_balance={},
            quarterly_cash={},
            annual_period_end="2025-03-31",
            as_of_date="not-a-date",
        )
        assert overlay.applied is False


class TestDeterminism:
    def test_identical_inputs_produce_identical_overlays(self):
        kwargs = dict(
            quarterly_income=_quarterly_income(FOUR_QUARTERS),
            quarterly_balance=_quarterly_balance([("2026-06-30", 500.0)]),
            quarterly_cash={},
            annual_period_end="2025-03-31",
            as_of_date="2026-07-25",
        )
        first = build_interim_overlay(**kwargs).to_dict()
        for _ in range(5):
            assert build_interim_overlay(**kwargs).to_dict() == first

    def test_dict_ordering_does_not_change_the_result(self):
        forward = _quarterly_income(FOUR_QUARTERS)
        reversed_order = _quarterly_income(list(reversed(FOUR_QUARTERS)))
        common = dict(
            quarterly_balance={},
            quarterly_cash={},
            annual_period_end="2025-03-31",
            as_of_date="2026-07-25",
        )
        assert (
            build_interim_overlay(quarterly_income=forward, **common).to_dict()
            == build_interim_overlay(quarterly_income=reversed_order, **common).to_dict()
        )


class TestProvenance:
    def test_every_overlaid_field_is_attributed(self):
        overlay = build_interim_overlay(
            quarterly_income=_quarterly_income(FOUR_QUARTERS),
            quarterly_balance=_quarterly_balance([("2026-06-30", 500.0)]),
            quarterly_cash={},
            annual_period_end="2025-03-31",
            as_of_date="2026-07-25",
        )
        assert set(overlay.values) == set(overlay.provenance)
        for name, record in overlay.provenance.items():
            assert record.field == name
            assert record.tier == TIER_INTERIM
            assert record.basis == BASIS_INTERIM
            assert record.known_by_date <= "2026-07-25"

    def test_annual_provenance_marks_tier_one(self):
        records = annual_provenance(["latest_revenue"], period_end="2025-03-31")
        assert records["latest_revenue"].tier == 1
        assert records["latest_revenue"].basis == BASIS_ANNUAL


# ---------------------------------------------------------------------------
# Integration: the overlay as it behaves through the real ingestion service
# ---------------------------------------------------------------------------


def _frame(payload):
    class _F:
        def to_dict(self):
            return payload

    return _F()


def _build_service(*, annual_periods, annual_overrides=None, quarters=True):
    from investment_research.data.fundamental.fetcher import FundamentalIngestionService

    income = {
        p: {"Total Revenue": 1000.0, "Operating Income": 250.0, "Net Income": 200.0, "EBITDA": 300.0}
        for p in annual_periods
    }
    balance = {
        p: {
            "Total Debt": 500.0,
            "Cash And Cash Equivalents": 100.0,
            "Stockholders Equity": 2000.0,
            "Current Assets": 900.0,
            "Current Liabilities": 400.0,
            "Total Assets": 6000.0,
        }
        for p in annual_periods
    }
    cash = {p: {"Free Cash Flow": 180.0, "Operating Cash Flow": 220.0} for p in annual_periods}
    for statement, field_name in (annual_overrides or []):
        target = {"income": income, "balance": balance, "cash": cash}[statement]
        for period in target:
            target[period].pop(field_name, None)

    qp = ["2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30"] if quarters else []
    q_income = {
        p: {"Total Revenue": 400.0, "Operating Income": 90.0, "Net Income": 75.0, "EBITDA": 110.0}
        for p in qp
    }
    q_balance = {
        p: {
            "Total Debt": 620.0,
            "Cash And Cash Equivalents": 150.0,
            "Stockholders Equity": 2600.0,
            "Current Assets": 1100.0,
            "Current Liabilities": 450.0,
            "Total Assets": 7200.0,
        }
        for p in qp
    }
    q_cash = {p: {"Free Cash Flow": 60.0, "Operating Cash Flow": 70.0} for p in qp}

    class _Ticker:
        info = {"currency": "INR", "sector": "Energy", "industry": "x", "marketCap": 15_000_000.0}
        financials = _frame(income)
        balance_sheet = _frame(balance)
        cashflow = _frame(cash)
        quarterly_financials = _frame(q_income)
        quarterly_balance_sheet = _frame(q_balance)
        quarterly_cashflow = _frame(q_cash)

    class _Client:
        def Ticker(self, symbol):
            return _Ticker()

    class _Store:
        def save_snapshot(self, snapshot):
            pass

    return FundamentalIngestionService(store=_Store(), client=_Client())


class TestIngestionIntegration:
    AS_OF = "2026-07-25"

    def test_stale_annual_switches_basis_and_uses_ttm(self):
        service = _build_service(annual_periods=["2025-03-31", "2024-03-31", "2023-03-31"])
        snap = service.fetch_snapshot("HDFCBANK.NS", "INDIA", as_of_date=self.AS_OF)

        assert snap.statement_basis == BASIS_INTERIM
        assert snap.source_freshness["annual_statement_age_days"] == 481
        assert snap.effective_statement_age_days == 25
        assert snap.effective_period_end == "2026-06-30"
        assert snap.derived_metrics["latest_revenue"] == pytest.approx(1600.0)
        assert snap.derived_metrics["latest_equity"] == pytest.approx(2600.0)

    def test_current_annual_keeps_audited_basis_and_values(self):
        service = _build_service(annual_periods=["2026-03-31", "2025-03-31", "2024-03-31"])
        snap = service.fetch_snapshot("RELIANCE.NS", "INDIA", as_of_date=self.AS_OF)

        assert snap.statement_basis == BASIS_ANNUAL
        assert snap.effective_statement_age_days == 116
        # Audited annual values are retained, not replaced by the TTM view.
        assert snap.derived_metrics["latest_revenue"] == pytest.approx(1000.0)
        assert snap.derived_metrics["latest_equity"] == pytest.approx(2000.0)

    def test_gap_fill_does_not_change_the_basis(self):
        """A field the annual statement lacks is filled from quarterly data."""
        service = _build_service(
            annual_periods=["2026-03-31", "2025-03-31", "2024-03-31"],
            annual_overrides=[("balance", "Total Debt")],
        )
        snap = service.fetch_snapshot("RELIANCE.NS", "INDIA", as_of_date=self.AS_OF)

        assert snap.statement_basis == BASIS_ANNUAL
        assert snap.derived_metrics["latest_total_debt"] == pytest.approx(620.0)
        assert snap.field_provenance["latest_total_debt"]["source"] == SOURCE_POINT
        # Everything else stays on the audited annual basis.
        assert snap.field_provenance["latest_equity"]["source"] == "yfinance:annual"
        assert "latest_total_debt" not in snap.missing_fields

    def test_every_scored_field_carries_provenance(self):
        service = _build_service(annual_periods=["2025-03-31", "2024-03-31", "2023-03-31"])
        snap = service.fetch_snapshot("HDFCBANK.NS", "INDIA", as_of_date=self.AS_OF)
        for name in ("latest_revenue", "latest_net_income", "latest_equity", "latest_total_debt"):
            record = snap.field_provenance[name]
            assert record["period_end"]
            assert record["known_by_date"] <= self.AS_OF
            assert record["tier"] in (1, 2)


class TestLadderProvenance:
    """Tier 3 must be attributable too, or the ladder leaks silent substitutions."""

    def _store_with_rows(self, tmp_path):
        """Return ``(store, known_by)``.

        ``known_by`` is derived from the import timestamp rather than hardcoded.
        The store gates on ``imported_at <= cutoff`` as well as
        ``period_end <= cutoff``, so a fixed cutoff makes the test pass on the
        day it was written and fail every day after.
        """

        from investment_research.data.screener_import.store import ScreenerImportStore

        store = ScreenerImportStore(tmp_path / "screener.sqlite")
        csv_path = tmp_path / "fundamentals.csv"
        rows = [
            f"HDFCBANK.NS,{period},annual,consolidated,INR,crore,1000,200,150"
            for period in ("2026-03-31", "2025-03-31", "2024-03-31")
        ]
        csv_path.write_text(
            "ticker,period_end,period_type,scope,currency,value_scale,"
            "revenue,net_income,equity\n" + "\n".join(rows) + "\n"
        )
        result = store.import_csv(csv_path, kind="fundamentals")
        return store, str(result["imported_at"])[:10]

    def test_import_is_invisible_before_it_happened(self, tmp_path):
        """Point-in-time gate: a cutoff before the import date sees nothing."""
        store, known_by = self._store_with_rows(tmp_path)
        assert store.fundamental_history("HDFCBANK.NS", known_by, period_type="annual")
        assert not store.fundamental_history(
            "HDFCBANK.NS", "2020-01-01", period_type="annual"
        )

    def test_screener_filled_field_is_marked_tier_three(self, tmp_path):
        from investment_research.data.fundamental.schemas import FundamentalSnapshot
        from investment_research.data.screener_import.store import merge_snapshot_with_import

        store, known_by = self._store_with_rows(tmp_path)
        snapshot = FundamentalSnapshot(
            ticker="HDFCBANK.NS",
            market="INDIA",
            currency="INR",
            sector="Financial Services",
            industry="Banks",
            as_of_date=known_by,
            fiscal_period_end="2025-03-31",
            raw_statements={},
            derived_metrics={
                "latest_revenue": 500.0,
                "latest_equity": None,
                "annual_revenue": {"2025-03-31": 500.0},
            },
            missing_fields=["latest_equity"],
            eligibility_status="ELIGIBLE",
            eligibility_reasons=[],
            source_freshness={"annual_statement_age_days": 481},
            field_provenance={
                name: record.to_dict()
                for name, record in annual_provenance(
                    ["latest_revenue", "latest_equity"], period_end="2025-03-31"
                ).items()
            },
        )

        merged, _ = merge_snapshot_with_import(snapshot, store, known_by=known_by)

        filled = merged.field_provenance["latest_equity"]
        assert filled["source"] == "screener_import:annual"
        assert filled["tier"] == 3
        # A value the provider did supply must keep its own attribution.
        assert merged.field_provenance["latest_revenue"]["source"] == "yfinance:annual"
        assert merged.field_provenance["latest_revenue"]["tier"] == 1
        # And the persisted copy must agree, or provenance is lost on reload.
        assert (
            merged.source_freshness["field_provenance"]["latest_equity"]["source"]
            == "screener_import:annual"
        )


class TestHdfcBankRegression:
    """The case that motivated this work: a bank with 481-day-old annuals."""

    AS_OF = "2026-07-25"
    ANNUAL_END = "2025-03-31"

    def test_stale_annual_is_replaced_by_current_quarterly_view(self):
        assert statement_age_days(self.AS_OF, self.ANNUAL_END) == 481

        overlay = build_interim_overlay(
            quarterly_income=_quarterly_income(FOUR_QUARTERS),
            quarterly_balance=_quarterly_balance([("2026-06-30", 500.0)]),
            quarterly_cash={},
            annual_period_end=self.ANNUAL_END,
            as_of_date=self.AS_OF,
        )

        assert overlay.applied is True
        assert overlay.period_end == "2026-06-30"
        assert overlay.freshness_gain_days == 456
        # 481 days stale becomes 25 days current.
        assert statement_age_days(self.AS_OF, overlay.period_end) == 25
