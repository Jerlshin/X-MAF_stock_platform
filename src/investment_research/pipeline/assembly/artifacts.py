"""Write a finished run to disk: run id, Markdown, PDF.

Rendering is `reporting/`'s job and must stay free of I/O; deciding *where* a
rendered artifact lands, and handling the case where the PDF toolchain is
absent, is the pipeline's. Keeping the two apart is what lets the renderers be
pure functions of the scored state.

The PDF price fetcher is injected from here rather than constructed inside the
renderer, and it is deliberately inert on a replay or a cache-only run: a
report reproduced from a manifest must not reach the network for a chart, or
the replay is no longer a function of the manifest alone.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from investment_research.data.acquisition.us.market_data import MarketDataService
from investment_research.pipeline.assembly.diagnostics import compact_error


def slug(value: str) -> str:
    """Reduce a value to a filesystem-safe token."""

    return re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-") or "run"


def make_run_id(tickers: list[str]) -> str:
    """Mint a run id that sorts by time and names its subject.

    The manifest filename is derived from this, so the corpus stays readable
    without opening any file. At most eight tickers are named to keep the
    filename usable.
    """

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return slug(f"live-{stamp}-{'-'.join(tickers[:8])}")


def write_markdown_report(report_markdown: str, *, report_dir: str | Path, run_id: str) -> Path:
    """Write the Markdown report and return its path."""

    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{slug(run_id)}.md"
    path.write_text(report_markdown, encoding="utf-8")
    return path


def write_pdf_report(
    final_state: dict[str, Any],
    *,
    report_dir: str | Path,
    run_id: str,
    diagnostics: list[str],
    report_audience: str = "retail",
    replay_mode: bool = False,
    cache_only: bool = False,
) -> Path | None:
    """Render the evidence-first PDF report; fall back gracefully if deps are missing."""

    from investment_research.orchestration.reports.pdf_report import (
        ReportDependencyError,
        render_pdf_report,
    )

    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{slug(run_id)}.pdf"

    if replay_mode or cache_only:
        def _price_fetcher(_symbol: str, _start: str, _end: str):
            return pd.DataFrame()
    else:
        price_service = MarketDataService()

        def _price_fetcher(symbol: str, start: str, end: str):
            return price_service.fetch_price_history(symbol, start, end)

    try:
        return render_pdf_report(
            final_state,
            path,
            price_fetcher=_price_fetcher,
            audience=report_audience,
        )
    except ReportDependencyError as exc:
        diagnostics.append(f"report:pdf=skipped ({compact_error(exc)})")
    except Exception as exc:
        diagnostics.append(f"report:pdf=failed ({compact_error(exc)})")
    return None
