"""`investment-research-audit-panel` — audit a feature panel before promotion.

The exit code is the point of this command: a blocking finding returns 1, so a
promotion pipeline fails rather than shipping a panel with point-in-time
leakage or stale lineage. Training a model does not promote it.
"""

from __future__ import annotations

import argparse
from typing import Iterable

from investment_research.analysis.model_integrity import IntegrityFinding, audit_model_panel_path
from investment_research.platform.cli_support import emit_json


def _format_findings(findings: Iterable[IntegrityFinding]) -> list[str]:
    return [f"[{finding.severity.upper()}] {finding.code}: {finding.message}" for finding in findings]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit a LambdaMART feature panel for PIT and freshness safety."
    )
    parser.add_argument("--market", required=True, choices=("US", "INDIA"))
    parser.add_argument("--panel", required=True)
    parser.add_argument(
        "--decision-date", default=None, help="Optional live decision date for freshness checks."
    )
    parser.add_argument("--json", action="store_true", help="Print the structured report as JSON.")
    args = parser.parse_args(argv)

    report = audit_model_panel_path(
        args.panel,
        market=args.market,
        decision_date=args.decision_date,
    )
    if args.json:
        emit_json(report.to_dict(), default=None)
    else:
        print(
            f"market={report.market} rows={report.row_count} tickers={report.ticker_count} "
            f"dates={report.earliest_rebalance_date}..{report.latest_rebalance_date}"
        )
        for line in _format_findings(report.findings):
            print(line)
    return 1 if report.blocking else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
