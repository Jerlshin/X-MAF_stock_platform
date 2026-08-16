"""Deterministic-shape runtime metrics for pipeline observability.

Metric *values* such as elapsed time are intentionally excluded from the
canonical scoring payload.  The shape is stable and safe to expose through
``final_state``/``source_status`` without allowing observability to affect a
score, label, or replay decision.
"""

from __future__ import annotations

from typing import Any, Callable


from investment_research.contracts.versions import RUN_METRICS_VERSION


def _field(payload: Any, name: str, default: Any = None) -> Any:
    if payload is None:
        return default
    if isinstance(payload, dict):
        return payload.get(name, default)
    return getattr(payload, name, default)


def record_stage_duration(
    state: dict[str, Any],
    stage: str,
    duration_ms: float,
) -> dict[str, Any]:
    """Return ``state`` with one measured stage duration appended."""

    next_state = dict(state)
    metrics = dict(next_state.get("run_metrics", {}) or {})
    durations = dict(metrics.get("stage_durations_ms", {}) or {})
    durations[str(stage)] = round(max(0.0, float(duration_ms)), 3)
    metrics.update({"version": RUN_METRICS_VERSION, "stage_durations_ms": durations})
    next_state["run_metrics"] = metrics
    return next_state


def _sentiment_sample_count(state: dict[str, Any]) -> int:
    count = 0
    for output in (state.get("sentiment_outputs", {}) or {}).values():
        modalities = _field(output, "modalities", {}) or {}
        for name in ("news", "social", "transcript"):
            metric = _field(modalities, name)
            try:
                count += max(0, int(_field(metric, "sample_size", 0) or 0))
            except (TypeError, ValueError):
                continue
    return count


def _coverage_counters(source_status: dict[str, Any]) -> tuple[int, int]:
    coverage = source_status.get("india_ingestion") or {}
    try:
        provider_calls = max(0, int(_field(coverage, "provider_calls", 0) or 0))
    except (TypeError, ValueError):
        provider_calls = 0
    try:
        cache_hits = max(0, int(_field(coverage, "cache_hits", 0) or 0))
    except (TypeError, ValueError):
        cache_hits = 0
    return provider_calls, cache_hits


def _coverage_status_counts(source_status: dict[str, Any]) -> tuple[int, int]:
    coverage = source_status.get("india_ingestion") or {}
    statuses = _field(coverage, "statuses", {}) or {}
    stale = 0
    failed = 0
    for item in (statuses.values() if isinstance(statuses, dict) else ()):
        status = str(_field(item, "status", "") or "").lower()
        stale += int(status == "stale")
        failed += int(status in {"error", "empty", "skipped"})
    return stale, failed


def _rejected_evidence_count(state: dict[str, Any]) -> int:
    rejected = 0
    for ticker_status in (state.get("ingestion_status", {}) or {}).values():
        sources = _field(ticker_status, "source_status", {}) or {}
        for source_status in (sources.values() if isinstance(sources, dict) else ()):
            gate = _field(source_status, "entity_gate", {}) or {}
            reasons = _field(gate, "discard_reasons", {}) or {}
            if not isinstance(reasons, dict):
                continue
            for count in reasons.values():
                try:
                    rejected += max(0, int(count or 0))
                except (TypeError, ValueError):
                    continue
    return rejected


def finalize_run_metrics(
    state: dict[str, Any],
    *,
    total_duration_ms: float,
    source_status: dict[str, Any] | None = None,
    report_size_bytes: int | None = None,
) -> dict[str, Any]:
    """Attach bounded counters and the total duration to a completed state."""

    next_state = dict(state)
    metrics = dict(next_state.get("run_metrics", {}) or {})
    status = dict(source_status or next_state.get("source_status", {}) or {})
    provider_calls, cache_hits = _coverage_counters(status)
    stale_reads, failed_sources = _coverage_status_counts(status)
    screened = sum(
        len(list(items or []))
        for items in (next_state.get("text_corpus_stream", {}) or {}).values()
    )
    metrics.update(
        {
            "version": RUN_METRICS_VERSION,
            "total_duration_ms": round(max(0.0, float(total_duration_ms)), 3),
            "provider_calls": provider_calls,
            "cache_hits": cache_hits,
            "stale_reads": stale_reads,
            "failed_sources": failed_sources,
            "rejected_evidence": _rejected_evidence_count(next_state),
            "provider_cost": {
                "amount": 0.0 if provider_calls == 0 else None,
                "currency": None,
                "status": (
                    "zero_calls" if provider_calls == 0 else "pricing_not_configured"
                ),
            },
            "price_frame_cache_hits": sum(
                str(ticker) in (next_state.get("price_frames", {}) or {})
                for ticker in (next_state.get("tickers", []) or [])
            ),
            "sources_screened": screened,
            "sources_used": _sentiment_sample_count(next_state),
            "requested_tickers": len(next_state.get("tickers", []) or []),
            "scored_tickers": len(next_state.get("combined_recommendations", []) or []),
            "report_size_bytes": (
                max(0, int(report_size_bytes)) if report_size_bytes is not None else None
            ),
        }
    )
    next_state["run_metrics"] = metrics
    return next_state


def timed_node(name: str, node: Callable[[dict[str, Any]], dict[str, Any]]):
    """Wrap a graph node without changing its scoring inputs or outputs."""

    from time import perf_counter

    def invoke(state: dict[str, Any]) -> dict[str, Any]:
        started = perf_counter()
        result = node(state)
        return record_stage_duration(
            result,
            name,
            (perf_counter() - started) * 1_000.0,
        )

    invoke.__name__ = getattr(node, "__name__", name)
    invoke.__doc__ = getattr(node, "__doc__", None)
    return invoke


__all__ = [
    "RUN_METRICS_VERSION",
    "finalize_run_metrics",
    "record_stage_duration",
    "timed_node",
]
