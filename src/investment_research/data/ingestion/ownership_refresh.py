"""Refresh official NSE ownership evidence into the ownership store.

This is ingestion: it opens a network connection and writes records. It lived
in the pipeline composition root, which meant a *report* run was the thing that
wrote ownership data — the only remaining place where producing a report could
also mutate a store.

Moving it here does not change when it runs. `run_live_pipeline()` still calls
it from exactly the same point, for exactly the same runs, because *whether* a
report run may write at all is a cache-first policy decision (plan §20 Q4) and
not one a structural migration gets to make. What the move does is put the call
on the correct side of the boundary, so the policy question can be answered by
deleting one call site rather than by untangling a function.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

from investment_research.data.ownership.india.nse import NseOwnershipFetcher
from investment_research.data.ownership.store import OwnershipStore
from investment_research.platform.settings.runtime import DEFAULT_OWNERSHIP_DB_PATH


def _compact_error(exc: Exception, limit: int = 140) -> str:
    text = " ".join(str(exc).split())
    return text[: limit - 3].rstrip() + "..." if len(text) > limit else text


def refresh_india_ownership_data(
    tickers: list[str],
    *,
    as_of_date: str,
    db_path: str | Path = DEFAULT_OWNERSHIP_DB_PATH,
    fetcher: NseOwnershipFetcher | None = None,
    insider_lookback_days: int = 90,
) -> dict[str, str]:
    """Refresh official NSE ownership evidence before the scoring graph.

    Current exchange data must never be injected into a historical replay, so
    network retrieval is allowed only for today's decision date. Bulk/block
    deals and insider disclosures are fetched once market-wide; shareholding is
    fetched per company because that NSE endpoint is symbol-scoped.
    """

    if str(as_of_date)[:10] != date.today().isoformat():
        return {
            ticker: f"refresh_skipped:historical_as_of_{str(as_of_date)[:10]}"
            for ticker in tickers
        }
    if insider_lookback_days < 1:
        raise ValueError("insider_lookback_days must be positive")

    store = OwnershipStore(db_path)
    active_fetcher = fetcher or NseOwnershipFetcher(store=store)
    if active_fetcher.store is None:
        active_fetcher.store = store
    status_parts: dict[str, list[str]] = {ticker: [] for ticker in tickers}
    wanted = {ticker.upper(): ticker for ticker in tickers}

    try:
        deals = active_fetcher.fetch_deals()
        deal_counts = {ticker: 0 for ticker in tickers}
        for event in deals:
            requested = wanted.get(event.ticker.upper())
            if requested:
                deal_counts[requested] += 1
        for ticker in tickers:
            status_parts[ticker].append(f"nse_deals={deal_counts[ticker]}")
    except Exception as exc:
        error = _compact_error(exc)
        for ticker in tickers:
            status_parts[ticker].append(f"nse_deals_error={error}")

    insider_start = (
        datetime.fromisoformat(str(as_of_date)[:10]).date()
        - timedelta(days=insider_lookback_days)
    ).isoformat()
    try:
        insiders = active_fetcher.fetch_insider_trades(
            start=insider_start,
            end=str(as_of_date)[:10],
        )
        insider_counts = {ticker: 0 for ticker in tickers}
        for transaction in insiders:
            requested = wanted.get(transaction.ticker.upper())
            if requested:
                insider_counts[requested] += 1
        for ticker in tickers:
            status_parts[ticker].append(f"nse_insider={insider_counts[ticker]}")
    except Exception as exc:
        error = _compact_error(exc)
        for ticker in tickers:
            status_parts[ticker].append(f"nse_insider_error={error}")

    for ticker in tickers:
        try:
            snapshots = active_fetcher.fetch_shareholding(ticker=ticker)
            status_parts[ticker].append(f"nse_shareholding={len(snapshots)}")
        except Exception as exc:
            status_parts[ticker].append(
                f"nse_shareholding_error={_compact_error(exc)}"
            )
    return {
        ticker: "refresh:" + ",".join(parts)
        for ticker, parts in status_parts.items()
    }
