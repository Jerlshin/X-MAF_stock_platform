"""Run the unified StockStartAI investment research system.

Examples:
    venv/bin/python run_live_orchestrator.py --tickers GOOGL MSFT AAPL
    venv/bin/python run_live_orchestrator.py --tickers AAPL,MSFT --cache-only
    venv/bin/python run_live_orchestrator.py --tickers GOOGL MSFT AAPL --llm-explanations
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from investment_research.data.reference.universes import DEFAULT_TICKERS
from investment_research.platform.cli_support import emit_json
from investment_research.platform.serialization import model_dump as _model_dump
from investment_research.pipeline.runner import run_live_pipeline
from investment_research.platform.settings.runtime import DEFAULT_DB_PATH, DEFAULT_REPORT_DIR


def _print_summary(result) -> None:
    state = result.final_state
    print("=== Live Orchestrator Run ===")
    print(f"Run ID: {result.run_id}")
    print(f"Report: {result.report_path or 'not saved'}")
    print(f"Manifest: {result.manifest_path or 'not saved'}")
    if result.report_pdf_path is None and result.report_path is not None:
        print("Note: PDF report unavailable (install reportlab + matplotlib); saved Markdown fallback.")

    print("\n=== Data Sources ===")
    for ticker, status in sorted(result.source_status.get("fundamentals", {}).items()):
        print(f"- fundamental:{ticker}: {status}")
    for source, status in sorted(result.source_status.get("regime", {}).items()):
        print(f"- regime:{source}: {status}")
    for ticker, status in sorted(result.source_status.get("sentiment", {}).items()):
        print(f"- sentiment:{ticker}: {status.get('status', 'unknown')} ({status.get('count', 0)} signals)")
    model_panel = result.source_status.get("model_feature_panel")
    print(f"- model_feature_panel: {model_panel or 'not used'}")
    print(
        "- model_feature_status: "
        f"{result.source_status.get('model_feature_panel_status', 'not_used')}"
    )
    model_safety = result.source_status.get("model_feature_safety") or {}
    if model_safety:
        finding_codes = [
            str(finding.get("code"))
            for finding in model_safety.get("findings", [])
            if finding.get("code")
        ]
        print(
            "- model_feature_safety: "
            f"allowed={model_safety.get('allowed')}, "
            f"artifact={model_safety.get('artifact_status')}, "
            f"latest={model_safety.get('latest_rebalance_date') or 'N/A'}, "
            f"age_days={model_safety.get('panel_age_days')}, "
            f"findings={','.join(finding_codes) or 'none'}"
        )

    run_metrics = state.get("run_metrics", {}) or {}
    if run_metrics:
        print("\n=== Run Metrics ===")
        print(
            f"total_ms={run_metrics.get('total_duration_ms')}, "
            f"provider_calls={run_metrics.get('provider_calls')}, "
            f"cache_hits={run_metrics.get('cache_hits')}, "
            f"stale_reads={run_metrics.get('stale_reads')}, "
            f"rejected_evidence={run_metrics.get('rejected_evidence')}"
        )

    print("\n=== Diagnostics ===")
    for item in state.get("diagnostics", []):
        print(f"- {item}")

    print("\n=== Regime ===")
    regime = state.get("regime_output")
    if regime is None:
        print("No regime output.")
    else:
        print(
            f"overall={regime.overall_regime}, equity={regime.equity_trend_regime}, "
            f"vol={regime.volatility_regime}, rates={regime.rate_regime}, "
            f"macro={regime.macro_growth_regime}, confidence={regime.confidence:.2f}"
        )

    print("\n=== Combined Recommendations ===")
    recommendations = state.get("combined_recommendations", [])
    if not recommendations:
        print("No combined recommendations.")
    for recommendation in recommendations:
        print(
            f"{recommendation.ticker}: final={recommendation.final_label}, "
            f"base={recommendation.base_label}, combined={recommendation.combined_score:.2f}, "
            f"confidence={recommendation.adjusted_confidence}, source={recommendation.explanation_source}"
        )

    print("\n=== Errors ===")
    errors = state.get("errors", {})
    if not errors:
        print("None")
    else:
        for ticker, messages in errors.items():
            for message in messages:
                print(f"- {ticker}: {message}")


def build_parser() -> argparse.ArgumentParser:
    """Build the report CLI parser.

    Separate from `parse_args` so the flag set can be asserted directly: every
    option here is documented and frozen (plan §14.1), including the deprecated
    `--cache-only`, and a rename breaks runbooks rather than a test.
    """

    parser = argparse.ArgumentParser(description="Run the live/cache-aware StockStartAI investment research system.")
    parser.add_argument("--tickers", nargs="+", default=list(DEFAULT_TICKERS), help="Tickers to analyze.")
    parser.add_argument("--market", default="US", help="Market label for fundamental snapshots.")
    parser.add_argument(
        "--horizon",
        choices=["long_term", "short_term", "intraday"],
        default="long_term",
        help="Investment plan used to interpret regime risk.",
    )
    parser.add_argument("--as-of-date", default=None, help="Optional YYYY-MM-DD report date.")
    parser.add_argument("--db-path", default=DEFAULT_DB_PATH, help="SQLite fundamental snapshot cache.")
    parser.add_argument("--report-dir", default=DEFAULT_REPORT_DIR, help="Directory for generated PDF reports (Markdown fallback).")
    refresh = parser.add_mutually_exclusive_group()
    refresh.add_argument(
        "--refresh-data",
        action="store_true",
        help="Explicitly allow live refresh for today's run; scheduled jobs remain preferred.",
    )
    refresh.add_argument(
        "--cache-only",
        action="store_true",
        help="Deprecated explicit form of the default cache-only behavior.",
    )
    parser.add_argument("--no-cache-fallback", action="store_true", help="Fail missing data instead of falling back to cache.")
    parser.add_argument("--no-macro", action="store_true", help="Skip FRED macro regime inputs.")
    parser.add_argument("--model-feature-panel", default="", help="Optional LambdaMART feature parquet.")
    parser.add_argument(
        "--no-live-model-features",
        action="store_true",
        help="Skip live feature building and use the market's prepared panel instead.",
    )
    parser.add_argument(
        "--sentiment-lookback-days",
        type=int,
        choices=range(1, 31),
        default=7,
        metavar="1-30",
        help="X-MAF ingestion lookback window.",
    )
    parser.add_argument("--llm-explanations", action="store_true", help="Use Ollama explanations in the combiner.")
    parser.add_argument("--ollama-model", default="", help="Optional Ollama model override.")
    parser.add_argument(
        "--replay-manifest",
        default="",
        help="Replay an immutable manifest with zero live data calls.",
    )
    parser.add_argument(
        "--manifest-path",
        default="",
        help="Optional output path for the captured live-run manifest.",
    )
    parser.add_argument(
        "--no-manifest",
        action="store_true",
        help="Do not save a scoring-input manifest for a live run.",
    )
    parser.add_argument(
        "--no-label-stability",
        action="store_true",
        help="Publish the raw label without long-term hysteresis.",
    )
    parser.add_argument(
        "--label-history-db",
        default="",
        help="Optional SQLite path for label-policy observations.",
    )
    parser.add_argument(
        "--report-audience",
        choices=["retail", "analyst"],
        default="retail",
        help="Simple retail report (default) or retail report plus detailed evidence appendix.",
    )
    parser.add_argument(
        "--enable-capital-returns",
        action="store_true",
        help="Show display-only ROIC, WACC-range, reinvestment, and capital-allocation analysis.",
    )
    parser.add_argument(
        "--enable-valuation",
        action="store_true",
        help="Show display-only reverse DCF, scenarios, sensitivities, and valuation verdict.",
    )
    parser.add_argument(
        "--enable-phase8-analysis",
        action="store_true",
        help="Show the display-only moat proxy, governance evidence, measurable thesis, and section evidence ledger.",
    )
    parser.add_argument("--json", action="store_true", help="Print a compact JSON payload instead of text.")
    return parser


def parse_args() -> argparse.Namespace:
    return build_parser().parse_args()


def main() -> None:
    from investment_research.platform.environment import load_project_environment

    load_project_environment()
    args = parse_args()
    result = run_live_pipeline(
        args.tickers,
        market=args.market,
        horizon=args.horizon,
        as_of_date=args.as_of_date,
        db_path=args.db_path,
        report_dir=args.report_dir,
        refresh_data=bool(args.refresh_data and not args.cache_only),
        allow_cache_fallback=not args.no_cache_fallback,
        include_macro=not args.no_macro,
        model_feature_panel=args.model_feature_panel or None,
        use_live_model_features=not args.no_live_model_features,
        sentiment_lookback_days=args.sentiment_lookback_days,
        enable_llm_explanations=args.llm_explanations,
        ollama_model=args.ollama_model or None,
        save_manifest_snapshot=not args.no_manifest,
        manifest_path=args.manifest_path or None,
        replay_manifest=args.replay_manifest or None,
        enable_label_stability=not args.no_label_stability,
        label_history_db_path=args.label_history_db or None,
        report_audience=args.report_audience,
        enable_capital_returns=args.enable_capital_returns,
        enable_valuation=args.enable_valuation,
        enable_phase8_analysis=args.enable_phase8_analysis,
    )

    if args.json:
        state = result.final_state
        payload = {
            "run_id": result.run_id,
            "report_audience": state.get("report_audience", args.report_audience),
            "report_path": str(result.report_path) if result.report_path else None,
            "manifest_path": str(result.manifest_path) if result.manifest_path else None,
            "source_status": result.source_status,
            "diagnostics": state.get("diagnostics", []),
            "errors": state.get("errors", {}),
            "regime": _model_dump(state.get("regime_output")) if state.get("regime_output") else None,
            "sentiment": {
                ticker: _model_dump(output)
                for ticker, output in state.get("sentiment_outputs", {}).items()
            },
            "recommendations": [_model_dump(item) for item in state.get("combined_recommendations", [])],
        }
        emit_json(payload, default=None)
        return

    _print_summary(result)


if __name__ == "__main__":
    main()
