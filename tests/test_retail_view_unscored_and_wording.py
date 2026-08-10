"""Unscored tickers must not look like bad scores, and confidence sentences must parse.

Both defects were found in the 2026-07-28 FEDERALBNK/BANKBARODA/BANDHANBNK run:
FEDERALBNK was never scored yet appeared in the results table with ``0.0``, and
every ticker carried the sentence "high confidence because the ranking model was
unavailable".
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from investment_research.orchestration.reports.retail_view import (
    build_retail_report_view,
    retail_narrative_text,
)


@dataclass
class _Assessment:
    label: str
    evidence_sufficiency: float
    signal_agreement: float
    limiting_factors: list = field(default_factory=list)
    components: list = field(default_factory=list)


@dataclass
class _Rec:
    ticker: str
    combined_score: float
    published_label: str
    final_label: str
    confidence_assessment: _Assessment
    near_boundary: bool = False
    modifiers: list = field(default_factory=list)
    risk_warnings: list = field(default_factory=list)


@dataclass
class _Output:
    ticker: str
    key_metrics: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)
    peer_group_type: str = "sector"
    peer_group_label: str = "Financial Services"
    peer_count: int = 7
    annual_statement_age_days: int = 116
    effective_statement_age_days: int = 116
    statement_basis: str = "audited_annual"


@dataclass
class _Snapshot:
    ticker: str
    sector: str = "Financial Services"
    industry: str = "Banks - Regional"


def _state(*, scored: dict, unscored: dict | None = None) -> dict:
    unscored = unscored or {}
    return {
        "run_id": "test-run",
        "as_of_date": "2026-07-28",
        "market": "INDIA",
        "horizon": "long_term",
        "tickers": [*unscored, *scored],
        "fundamental_outputs": [_Output(t) for t in scored],
        "fundamental_snapshots": [_Snapshot(t) for t in scored],
        "combined_recommendations": [
            _Rec(t, score, label, label, assessment)
            for t, (score, label, assessment) in scored.items()
        ],
        "sentiment_outputs": {},
        "errors": {t: [err] for t, (err, _status) in unscored.items()},
        "source_status": {
            "fundamentals": {t: status for t, (_err, status) in unscored.items()}
        },
    }


HIGH = _Assessment(
    "high", 0.78, 0.72,
    limiting_factors=["Model availability: deterministic-only:quarantined:stale_model_panel"],
)
NO_LIMIT = _Assessment("moderate", 0.80, 0.65, limiting_factors=[])
LOW = _Assessment("low", 0.55, 0.45, limiting_factors=["Statement freshness: 481d"])


class TestUnscoredTickers:
    def test_unscored_ticker_is_excluded_from_the_scored_list(self):
        view = build_retail_report_view(
            _state(
                scored={"BANDHANBNK.NS": (52.8, "BUY", HIGH)},
                unscored={"FEDERALBNK.NS": ("No usable fundamental snapshot.", "fetch_error:HTTPError")},
            )
        )
        assert [s.ticker for s in view.stocks] == ["BANDHANBNK.NS"]
        assert [u.ticker for u in view.unavailable_stocks] == ["FEDERALBNK.NS"]

    def test_unscored_ticker_never_receives_a_numeric_score(self):
        """The core regression: 0.0 reads as a verdict, not as missing data."""
        view = build_retail_report_view(
            _state(
                scored={"BANDHANBNK.NS": (52.8, "BUY", HIGH)},
                unscored={"FEDERALBNK.NS": ("No usable fundamental snapshot.", "fetch_error:HTTPError")},
            )
        )
        assert all(s.score != 0.0 for s in view.stocks)
        missing = view.unavailable_stocks[0]
        assert not hasattr(missing, "score")
        assert "0.0" not in missing.reason

    def test_requested_count_still_reports_every_ticker(self):
        view = build_retail_report_view(
            _state(
                scored={"A.NS": (50.0, "HOLD", NO_LIMIT), "B.NS": (60.0, "BUY", NO_LIMIT)},
                unscored={"C.NS": ("No usable fundamental snapshot.", "")},
            )
        )
        assert view.requested_count == 3
        assert len(view.stocks) == 2

    @pytest.mark.parametrize(
        "error,status,expected_fragment",
        [
            ("No usable fundamental snapshot.", "fetch_error:HTTPError", "could not be retrieved"),
            ("No usable fundamental snapshot.", "", "No usable financial statements"),
            ("eligibility: INCOMPLETE", "loaded", "too incomplete to score"),
        ],
    )
    def test_reason_is_specific_and_plain(self, error, status, expected_fragment):
        view = build_retail_report_view(
            _state(scored={"A.NS": (50.0, "HOLD", NO_LIMIT)}, unscored={"C.NS": (error, status)})
        )
        assert expected_fragment in view.unavailable_stocks[0].reason

    def test_technical_detail_is_kept_for_the_appendix(self):
        view = build_retail_report_view(
            _state(
                scored={"A.NS": (50.0, "HOLD", NO_LIMIT)},
                unscored={"C.NS": ("No usable fundamental snapshot.", "fetch_error:HTTPError")},
            )
        )
        detail = view.unavailable_stocks[0].detail
        assert "fetch_error:HTTPError" in detail
        assert "No usable fundamental snapshot." in detail

    def test_narrative_mentions_the_unscored_ticker(self):
        view = build_retail_report_view(
            _state(
                scored={"A.NS": (50.0, "HOLD", NO_LIMIT)},
                unscored={"C.NS": ("No usable fundamental snapshot.", "")},
            )
        )
        assert "C.NS could not be scored" in retail_narrative_text(view)


class TestConfidenceWording:
    def test_high_confidence_is_never_caused_by_a_limitation(self):
        """The reported bug: "high confidence because the model was unavailable"."""
        view = build_retail_report_view(_state(scored={"A.NS": (52.8, "BUY", HIGH)}))
        stock = view.stocks[0]
        assert "confidence because" not in stock.summary.lower()
        assert "though the ranking model was unavailable" in stock.summary
        assert "main gap in the evidence" in stock.confidence_explanation

    def test_weak_confidence_keeps_the_causal_framing(self):
        view = build_retail_report_view(_state(scored={"A.NS": (38.0, "HOLD", LOW)}))
        stock = view.stocks[0]
        assert "mainly because the financial statements are not recent enough" in stock.summary

    def test_no_circular_limitation_sentence(self):
        """Previously emitted "the main limitation is that the evidence has limits"."""
        view = build_retail_report_view(_state(scored={"A.NS": (44.6, "HOLD", NO_LIMIT)}))
        text = " ".join(
            [view.stocks[0].summary, view.stocks[0].confidence_explanation]
        ).lower()
        assert "evidence has limits" not in text
        assert "limitation is that" not in text

    def test_confidence_word_is_not_doubled(self):
        for assessment in (HIGH, NO_LIMIT, LOW):
            view = build_retail_report_view(_state(scored={"A.NS": (50.0, "HOLD", assessment)}))
            assert "confidence confidence" not in view.stocks[0].summary.lower()
            assert "is high confidence" not in view.stocks[0].summary.lower()
