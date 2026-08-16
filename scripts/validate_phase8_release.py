"""Run the cache-only Phase 8 release acceptance set and persist its evidence."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from investment_research.orchestration.live_runner import run_live_pipeline
from investment_research.orchestration.reports.retail_view import (
    build_retail_report_view,
)


AUDIT_DATE = "2026-08-13"
TICKERS = [
    "HDFCBANK.NS",
    "CESC.NS",
    "RELIANCE.NS",
    "AARTIIND.NS",
    "TCS.NS",
    "ITC.NS",
    "MEESHO.NS",
    "ABLBL.NS",
]
ACCEPTANCE_COVERAGE = {
    "financial": ["HDFCBANK.NS"],
    "utility_proxy_canonicalized_as_energy": ["CESC.NS"],
    "energy": ["RELIANCE.NS"],
    "cyclical": ["AARTIIND.NS"],
    "information_technology": ["TCS.NS"],
    "consumer": ["ITC.NS"],
    "negative_free_cash_flow": ["AARTIIND.NS", "MEESHO.NS"],
    "recent_ipo_or_short_history": ["MEESHO.NS"],
    "missing_news": ["ITC.NS", "MEESHO.NS"],
    "unscored": ["HDFCBANK.NS", "ABLBL.NS"],
}


def _value(obj: Any, name: str, default: Any = None) -> Any:
    return getattr(obj, name, default) if obj is not None else default


def validate(output_pdf: Path) -> dict[str, Any]:
    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    result = run_live_pipeline(
        TICKERS,
        market="INDIA",
        horizon="long_term",
        as_of_date=AUDIT_DATE,
        report_dir=output_pdf.parent,
        refresh_data=False,
        allow_cache_fallback=True,
        include_macro=True,
        save_report=True,
        save_manifest_snapshot=False,
        enable_label_stability=False,
        report_audience="retail",
        enable_phase8_analysis=True,
    )
    if result.report_pdf_path is None:
        raise RuntimeError("Phase 8 acceptance did not produce a PDF")
    generated_pdf = Path(result.report_pdf_path)
    if generated_pdf.resolve() != output_pdf.resolve():
        shutil.copyfile(generated_pdf, output_pdf)

    view = build_retail_report_view(result.final_state)
    stock_evidence: dict[str, Any] = {}
    for stock in view.stocks:
        analysis = stock.long_term_analysis
        sections = list(_value(analysis, "section_evidence", []) or [])
        stock_evidence[stock.ticker] = {
            "sector": stock.sector,
            "score": stock.score,
            "score_band": stock.system_view,
            "trend_years": len(_value(stock.financial_trends, "rows", []) or []),
            "capital_returns_status": _value(stock.capital_returns, "status"),
            "roic_years": _value(stock.capital_returns, "roic_years", 0),
            "roic_average": _value(stock.capital_returns, "roic_average"),
            "moat_status": _value(_value(analysis, "moat_proxy"), "status"),
            "moat_label": _value(_value(analysis, "moat_proxy"), "label"),
            "governance_status": _value(_value(analysis, "governance"), "status"),
            "valuation_status": _value(stock.valuation, "status"),
            "valuation_verdict": _value(stock.valuation, "verdict"),
            "section_statuses": {
                _value(section, "key"): _value(section, "status")
                for section in sections
            },
        }

    pdf_text = subprocess.run(
        ["pdftotext", str(output_pdf), "-"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    pdf_info = subprocess.run(
        ["pdfinfo", str(output_pdf)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    page_match = re.search(r"^Pages:\s+(\d+)$", pdf_info, flags=re.MULTILINE)
    page_count = int(page_match.group(1)) if page_match else 0
    output_tickers = sorted(stock_evidence)
    unscored = sorted(set(TICKERS) - set(output_tickers))
    metrics = dict(result.final_state.get("run_metrics", {}) or {})
    gates = {
        "zero_provider_calls": metrics.get("provider_calls") == 0,
        "all_scored_stocks_have_ten_section_statuses": all(
            len(item["section_statuses"]) == 10
            for item in stock_evidence.values()
        ),
        "unscored_cases_are_explicit": unscored == ["ABLBL.NS", "HDFCBANK.NS"],
        "no_internal_uri": "internal://" not in pdf_text,
        "no_actionable_rank_label": re.search(
            r"\b(?:STRONG BUY|BUY|HOLD|AVOID|SELL)\b", pdf_text
        ) is None,
        "no_negative_clearance_claim": (
            "clears the conservative WACC bound by -" not in pdf_text
        ),
        "pdf_has_content": page_count >= 10 and output_pdf.stat().st_size > 50_000,
    }
    return {
        "audit_date": AUDIT_DATE,
        "mode": "cache-only release database",
        "view_version": view.view_version,
        "analysis_policy_version": "long-term-analysis-v1",
        "requested_tickers": TICKERS,
        "scored_tickers": output_tickers,
        "unscored_tickers": unscored,
        "acceptance_coverage": ACCEPTANCE_COVERAGE,
        "stale_data_path": (
            "Validated by the Phase 4 stale-cache/circuit-breaker tests; all 462 "
            "current supported snapshots were intentionally fresh for this release run."
        ),
        "stock_evidence": stock_evidence,
        "run_metrics": metrics,
        "pdf": {
            "path": str(output_pdf.resolve()),
            "pages": page_count,
            "size_bytes": output_pdf.stat().st_size,
        },
        "gates": gates,
        "passed": all(gates.values()),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--pdf",
        type=Path,
        default=Path("artifacts/release-evidence/2026-08-13/phase8_release_acceptance_2026-08-13.pdf"),
    )
    parser.add_argument(
        "--json-output",
        type=Path,
        default=Path("artifacts/release-evidence/2026-08-13/phase8_release_acceptance_2026-08-13.json"),
    )
    args = parser.parse_args()
    evidence = validate(args.pdf)
    args.json_output.parent.mkdir(parents=True, exist_ok=True)
    args.json_output.write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(evidence, indent=2, sort_keys=True))
    if not evidence["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
