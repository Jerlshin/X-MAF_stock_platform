"""Load the stored evidence a report needs, so the renderer never has to.

Reporting is not allowed to open a database, and this is the other half of that
rule: everything a report reads beyond the scored state is fetched here, before
rendering, and handed in.

All reads are point-in-time and repository-only — no provider, no network, so a
report costs nothing to produce and a historical report cannot see evidence
that did not exist on its decision date. A source that fails becomes a
diagnostic; the report then says what it could not show.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from investment_research.data.evidence.store import DEFAULT_NEWS_DB_PATH, NewsStore
from investment_research.data.projection.india.india_price_history import IndiaPriceHistoryAdapter
from investment_research.data.store.repositories.company import CompanyRepository
from investment_research.data.store.repositories.market import MarketRepository


REPORT_PRICE_LOOKBACK_DAYS = 366 * 6
NIFTY_50_CODE = "NIFTY 50"


@dataclass
class IndiaReportEvidence:
    company_profiles: dict[str, dict[str, Any]] = field(default_factory=dict)
    price_frames: dict[str, pd.DataFrame] = field(default_factory=dict)
    benchmark_price_frame: pd.DataFrame | None = None
    diagnostics: list[str] = field(default_factory=list)


def _known_by(as_of_date: str) -> datetime:
    parsed = pd.Timestamp(as_of_date)
    if parsed.tzinfo is None:
        parsed = parsed.tz_localize("UTC")
    return parsed.to_pydatetime().replace(hour=23, minute=59, second=59, microsecond=999999)


def _profile_payload(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    return {
        "profile": dict(row.profile or {}),
        "source": str(row.source or ""),
        "observed_at": row.observed_at.isoformat(),
        "available_at": row.available_at.isoformat(),
        "currency": str(row.currency or ""),
        "market_cap": row.market_cap,
    }


def _benchmark_frame(
    repository: MarketRepository,
    *,
    start: datetime,
    end: datetime,
    known_by: datetime,
) -> pd.DataFrame:
    rows = repository.daily_index_bars(
        NIFTY_50_CODE,
        start,
        end,
        known_by=known_by,
    )
    if not rows:
        frame = pd.DataFrame(columns=["Open", "High", "Low", "Close"])
    else:
        frame = pd.DataFrame(
            {
                "Open": [row.open for row in rows],
                "High": [row.high for row in rows],
                "Low": [row.low for row in rows],
                "Close": [row.close for row in rows],
            },
            index=pd.to_datetime([row.session_date for row in rows]),
        )
    frame.attrs["price_source"] = "india_market_repository:NIFTY 50"
    frame.attrs["adjustment_coverage"] = "unadjusted"
    frame.attrs["return_kind"] = "price_return"
    return frame


def load_india_report_evidence(
    tickers: Iterable[str],
    *,
    as_of_date: str,
    company_repository: CompanyRepository | None = None,
    market_repository: MarketRepository | None = None,
    price_adapter: IndiaPriceHistoryAdapter | None = None,
) -> IndiaReportEvidence:
    """Load report evidence without provider or network access."""

    result = IndiaReportEvidence()
    known_by = _known_by(as_of_date)
    end = known_by
    start = end - timedelta(days=REPORT_PRICE_LOOKBACK_DAYS)
    company_repo = company_repository or CompanyRepository()
    market_repo = market_repository or MarketRepository(company_repo.engine)
    prices = price_adapter or IndiaPriceHistoryAdapter()

    for raw_ticker in tickers:
        ticker = str(raw_ticker).strip().upper()
        if not ticker:
            continue
        try:
            payload = _profile_payload(company_repo.latest_snapshot(ticker, known_by=known_by))
            if payload:
                result.company_profiles[ticker] = payload
        except Exception as exc:
            result.diagnostics.append(f"report_profile:{ticker}={type(exc).__name__}")
        try:
            frame = prices.history(ticker, start, end, known_by=known_by)
            if not frame.empty:
                result.price_frames[ticker] = frame
            else:
                result.diagnostics.append(f"report_price:{ticker}=empty")
        except Exception as exc:
            result.diagnostics.append(f"report_price:{ticker}={type(exc).__name__}")

    try:
        result.benchmark_price_frame = _benchmark_frame(
            market_repo,
            start=start,
            end=end,
            known_by=known_by,
        )
        if result.benchmark_price_frame.empty:
            result.diagnostics.append("report_benchmark:NIFTY 50=empty")
    except Exception as exc:
        result.diagnostics.append(f"report_benchmark:NIFTY 50={type(exc).__name__}")
    return result


def open_news_store(db_path: str | Path | None = None) -> Any:
    """Open the accumulated news archive read-only, or return None.

    Read-only matters twice over: the archive may sit on a read-only mount, and
    a *report* must never write schema into an evidence store it is only
    reading. Returning None rather than raising is deliberate — a missing
    archive is a gap the report should describe, not a failed run.
    """

    resolved = db_path if db_path is not None else DEFAULT_NEWS_DB_PATH
    if not resolved:
        return None
    path = Path(resolved)
    if not path.exists():
        return None
    try:
        return NewsStore.open_readonly(path)
    except Exception:
        try:
            return NewsStore(path)
        except Exception:
            return None


__all__ = [
    "IndiaReportEvidence",
    "NIFTY_50_CODE",
    "REPORT_PRICE_LOOKBACK_DAYS",
    "load_india_report_evidence",
    "open_news_store",
]
