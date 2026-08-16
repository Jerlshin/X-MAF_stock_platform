"""Run a report in a spawned process, and shape its result for the wire.

The isolation is not defensive style, it is a hard requirement. Loading a
second LambdaMART model in one process aborts the interpreter on macOS, and an
aborted worker must not take a long-lived API server with it. So every report
runs in a `spawn`-context child, communicates over one Pipe message, and is
terminated on timeout.

`spawn` starts a fresh interpreter, which is why the worker loads the project
environment itself: an alternate ASGI launcher may never have loaded the dotenv
in the parent, and a feeder constructed without credentials silently degrades
rather than failing.
"""

from __future__ import annotations

import multiprocessing
import os
from typing import Any

from investment_research.platform.serialization import model_dump

DEFAULT_REPORT_TIMEOUT_SECONDS = 900.0
MIN_REPORT_TIMEOUT_SECONDS = 30.0


def serialize_pipeline_result(
    result: Any,
    *,
    fallback_market: str,
    fallback_horizon: str,
) -> dict[str, Any]:
    """Build the `/api/report` payload from a pipeline result.

    Every key here is part of the external contract; the retail view is the one
    typed view the UI, the PDF, and this response all render from.
    """

    from investment_research.reporting.retail_view import build_retail_report_view

    state = result.final_state
    retail_view = build_retail_report_view(state)
    report_audience = str(state.get("report_audience", "retail"))
    return {
        "run_id": result.run_id,
        "market": state.get("market", fallback_market),
        "horizon": state.get("horizon", fallback_horizon),
        "report_audience": report_audience,
        "download_url": f"/api/report/{result.run_id}/download",
        "report_path": str(result.report_path) if result.report_path else None,
        "report_pdf_path": str(result.report_pdf_path) if result.report_pdf_path else None,
        "manifest_path": str(result.manifest_path) if result.manifest_path else None,
        "report_markdown": result.report_markdown,
        "retail_view": retail_view.to_dict(),
        "source_status": result.source_status,
        "run_metrics": dict(state.get("run_metrics", {}) or {}),
        "diagnostics": state.get("diagnostics", []),
        "errors": state.get("errors", {}),
        "regime": model_dump(state.get("regime_output")) if state.get("regime_output") else None,
        "sentiment": {
            ticker: model_dump(output)
            for ticker, output in state.get("sentiment_outputs", {}).items()
        },
        "fundamentals": [model_dump(item) for item in state.get("fundamental_outputs", [])],
        "recommendations": [model_dump(item) for item in state.get("combined_recommendations", [])],
    }


def report_worker(send_connection: Any, pipeline_kwargs: dict[str, Any]) -> None:
    """Run native model code outside the long-lived FastAPI process."""

    try:
        # Spawned workers do not necessarily inherit dotenv side effects from
        # alternate ASGI launchers, so load before any feeder is constructed.
        from investment_research.platform.environment import load_project_environment
        from investment_research.pipeline.runner import run_live_pipeline

        load_project_environment()
        result = run_live_pipeline(**pipeline_kwargs)
        payload = serialize_pipeline_result(
            result,
            fallback_market=str(pipeline_kwargs["market"]),
            fallback_horizon=str(pipeline_kwargs["horizon"]),
        )
        send_connection.send({"ok": True, "payload": payload})
    except BaseException as exc:
        send_connection.send(
            {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        )
    finally:
        send_connection.close()


def report_timeout_seconds() -> float:
    raw_value = os.getenv(
        "INVESTMENT_RESEARCH_REPORT_TIMEOUT_SECONDS", str(int(DEFAULT_REPORT_TIMEOUT_SECONDS))
    )
    try:
        return max(MIN_REPORT_TIMEOUT_SECONDS, float(raw_value))
    except (TypeError, ValueError):
        return DEFAULT_REPORT_TIMEOUT_SECONDS


def run_pipeline_isolated(pipeline_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Return a report payload while containing any native worker abort."""

    context = multiprocessing.get_context("spawn")
    receive_connection, send_connection = context.Pipe(duplex=False)
    process = context.Process(
        target=report_worker,
        args=(send_connection, pipeline_kwargs),
        name="investment-report-worker",
    )
    process.start()
    send_connection.close()

    message: dict[str, Any] | None = None
    timed_out = False
    try:
        if receive_connection.poll(report_timeout_seconds()):
            try:
                message = receive_connection.recv()
            except EOFError:
                message = None
        else:
            timed_out = True
    finally:
        receive_connection.close()

    if timed_out and process.is_alive():
        process.terminate()
    process.join(timeout=10)
    if process.is_alive():
        process.kill()
        process.join(timeout=5)
    exit_code = process.exitcode
    process.close()

    if timed_out:
        raise RuntimeError("Report worker exceeded the configured timeout.")
    if message is None:
        raise RuntimeError(f"Report worker terminated unexpectedly (exit code {exit_code}).")
    if not message.get("ok"):
        raise RuntimeError(str(message.get("error") or "Report worker failed."))
    return dict(message["payload"])
