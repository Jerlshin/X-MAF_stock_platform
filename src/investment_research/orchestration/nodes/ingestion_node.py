"""Graph node that loads X-MAF's normalized sentiment inputs."""

from __future__ import annotations

from datetime import datetime, time, timezone
from typing import Any

from investment_research.orchestration.state import StockOrchestratorState
from investment_research.data.acquisition.feeds.aggregator import UnifiedDataFeeder
from investment_research.contracts.evidence import IngestionRequest


_DEFAULT_FEEDER: UnifiedDataFeeder | None = None


def _get_default_feeder() -> UnifiedDataFeeder:
    global _DEFAULT_FEEDER
    if _DEFAULT_FEEDER is None:
        _DEFAULT_FEEDER = UnifiedDataFeeder()
    return _DEFAULT_FEEDER


def _copy_errors(state: StockOrchestratorState) -> dict[str, list[str]]:
    return {ticker: list(messages) for ticker, messages in state.get("errors", {}).items()}


def _source_counts(signals: list[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for signal in signals:
        if isinstance(signal, dict):
            source = signal.get("source_name", "unknown")
        else:
            source = getattr(signal, "source_name", "unknown")
        source_name = str(source or "unknown")
        counts[source_name] = counts.get(source_name, 0) + 1
    return counts


def _feeder_source_status(feeder: Any) -> dict[str, Any]:
    raw = getattr(feeder, "last_source_status", {}) or {}
    return {str(source): dict(status) for source, status in raw.items() if isinstance(status, dict)}


def _retry_can_help(source_status: dict[str, Any]) -> bool:
    if not source_status:
        return True
    return any(status.get("status") == "empty" for status in source_status.values())


def _as_of_boundary(value: Any) -> datetime:
    """Resolve a report date to an inclusive UTC evidence boundary."""

    text = str(value or "").strip()
    if not text:
        return datetime.now(timezone.utc)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if len(text) <= 10:
        parsed = datetime.combine(parsed.date(), time.max, tzinfo=timezone.utc)
    elif parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def ingestion_node(state: StockOrchestratorState) -> StockOrchestratorState:
    """Fetch one normalized X-MAF signal stream per ticker.

    A ticker already present in ``text_corpus_stream`` is treated as caller-
    supplied input, including an explicitly empty list. This keeps the node
    deterministic in tests and lets API callers inject cached signals.
    """

    diagnostics = list(state.get("diagnostics", []))
    errors = _copy_errors(state)
    corpus = {
        ticker: list(signals)
        for ticker, signals in state.get("text_corpus_stream", {}).items()
    }
    statuses: dict[str, Any] = dict(state.get("ingestion_status", {}))
    feeder = state.get("ingestion_feeder") or _get_default_feeder()
    lookback_days = int(state.get("sentiment_lookback_days", 7))
    as_of = _as_of_boundary(state.get("as_of_date"))
    fetched = 0

    for ticker in state.get("tickers", []):
        if ticker in corpus:
            signals = corpus[ticker]
            statuses[ticker] = {
                "status": "provided",
                "count": len(signals),
                "sources": _source_counts(signals),
            }
            continue
        try:
            request = IngestionRequest(
                ticker=ticker,
                lookback_days=lookback_days,
                as_of=as_of,
            )
            signals = list(feeder.fetch_all(request))
            source_status = _feeder_source_status(feeder)
            attempted_lookbacks = [lookback_days]
            if not signals and lookback_days < 30 and _retry_can_help(source_status):
                retry_lookback = min(30, max(14, lookback_days * 2))
                retry_request = IngestionRequest(
                    ticker=ticker,
                    lookback_days=retry_lookback,
                    as_of=as_of,
                )
                signals = list(feeder.fetch_all(retry_request))
                source_status = _feeder_source_status(feeder)
                attempted_lookbacks.append(retry_lookback)
            corpus[ticker] = signals
            statuses[ticker] = {
                "status": "loaded" if signals else "empty",
                "count": len(signals),
                "sources": _source_counts(signals),
                "source_status": source_status,
                "attempted_lookbacks": attempted_lookbacks,
            }
            if not signals:
                reason_text = ", ".join(
                    f"{source}={item.get('status')}:{item.get('reason') or 'no matching items'}"
                    for source, item in sorted(source_status.items())
                )
                diagnostics.append(
                    f"ingestion_node: {ticker} has no sentiment evidence after "
                    f"lookbacks={attempted_lookbacks} ({reason_text or 'no source detail'})"
                )
            fetched += 1
        except Exception as exc:
            corpus[ticker] = []
            statuses[ticker] = {
                "status": "error",
                "count": 0,
                "sources": {},
                "reason": f"{type(exc).__name__}: {exc}",
            }
            errors.setdefault(ticker, []).append(f"ingestion_node: {exc}")

    signal_count = sum(len(signals) for signals in corpus.values())
    diagnostics.append(
        f"ingestion_node: loaded {signal_count} signals for "
        f"{len(corpus)}/{len(state.get('tickers', []))} tickers ({fetched} fetched)"
    )

    next_state: StockOrchestratorState = dict(state)
    next_state["text_corpus_stream"] = corpus
    next_state["ingestion_status"] = statuses
    # Expose the live news store so the report digest reads the same file the
    # feeder just wrote, without opening a second writable connection.
    news_store = getattr(feeder, "news_store", None)
    if news_store is not None:
        next_state["news_store"] = news_store
    next_state["diagnostics"] = diagnostics
    next_state["errors"] = errors
    return next_state
