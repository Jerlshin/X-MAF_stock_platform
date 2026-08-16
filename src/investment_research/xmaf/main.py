"""
X-MAF trial-run entrypoint.

Runs UnifiedDataFeeder -> SentimentNode for one ticker and writes:
  - raw ingested signals   -> data/raw/<TICKER>_<timestamp>.jsonl
  - sentiment alpha factor -> data/processed/<TICKER>_<timestamp>_sentiment.json
  - full execution log     -> logs/xmaf.log (config/logging.conf)

Usage:
    python -m investment_research.xmaf.main --ticker NVDA --lookback-days 7
"""

from __future__ import annotations

import argparse
import json
import logging
import logging.config
from datetime import datetime, timezone
from pathlib import Path

from investment_research.platform.environment import load_project_environment
from investment_research.platform.paths import (
    CONFIG_ROOT,
    LOG_ROOT,
    SENTIMENT_DATASETS_ROOT,
    WORKTREE_ROOT,
)

PROJECT_ROOT = WORKTREE_ROOT
LOG_DIR = LOG_ROOT
LOG_PATH = LOG_DIR / "xmaf.log"


def _load_environment() -> None:
    """Load local credentials without overriding explicitly exported values."""

    load_project_environment()


def _setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    conf_path = CONFIG_ROOT / "xmaf" / "logging.conf"
    logging.config.fileConfig(
        conf_path,
        defaults={"logfilename": str(LOG_PATH)},
        disable_existing_loggers=False,
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="X-MAF trial run: ingestion -> sentiment node")
    parser.add_argument("--ticker", required=True, help="Equity ticker, e.g. NVDA")
    parser.add_argument("--lookback-days", type=int, default=7)
    parser.add_argument(
        "--regime",
        default=None,
        choices=["STABLE_BULL", "STABLE_BEAR", "HIGH_VOL_PANIC", "RECOVERY", "UNKNOWN"],
        help="Optional market_regime override (defaults to UNKNOWN inside the node).",
    )
    return parser.parse_args()


def main() -> None:
    _load_environment()
    _setup_logging()
    logger = logging.getLogger("xmaf.main")
    args = _parse_args()

    # Imports deferred until after logging is configured so the optional-dependency
    # warnings emitted at module import time (FinBERT/spaCy/etc.) land in the log file.
    from investment_research.xmaf.connectors.aggregator import UnifiedDataFeeder
    from investment_research.contracts.evidence import IngestionRequest
    from investment_research.xmaf.state_machine.nodes.sentiment_node.engine import SentimentNode

    ticker = args.ticker.upper()
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    logger.info("=== X-MAF trial run start: ticker=%s lookback=%dd ===", ticker, args.lookback_days)

    request = IngestionRequest(ticker=ticker, lookback_days=args.lookback_days)
    signals = UnifiedDataFeeder().fetch_all(request)

    by_source: dict[str, int] = {}
    by_content_type: dict[str, int] = {}
    for sig in signals:
        by_source[sig.source_name] = by_source.get(sig.source_name, 0) + 1
        ct = sig.content_type.value if hasattr(sig.content_type, "value") else sig.content_type
        by_content_type[ct] = by_content_type.get(ct, 0) + 1
    logger.info(
        "Ingestion complete: %d signals total, by_source=%s by_content_type=%s",
        len(signals), by_source, by_content_type,
    )

    raw_dir = SENTIMENT_DATASETS_ROOT / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / f"{ticker}_{ts}.jsonl"
    with raw_path.open("w", encoding="utf-8") as f:
        for sig in signals:
            f.write(json.dumps(sig.model_dump(mode="json")) + "\n")
    logger.info("Raw signals written to %s", raw_path)

    market_regime = None
    if args.regime:
        market_regime = {
            "label": args.regime,
            "volatility": 0.0,
            "sahm_indicator": 0.0,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    state = {
        "ticker": ticker,
        "lookback_days": args.lookback_days,
        "text_corpus_stream": signals,
        "market_regime": market_regime,
    }

    result = SentimentNode()(state)
    report = result["sentiment_analysis_report"]

    processed_dir = SENTIMENT_DATASETS_ROOT / "processed"
    processed_dir.mkdir(parents=True, exist_ok=True)
    report_path = processed_dir / f"{ticker}_{ts}_sentiment.json"
    with report_path.open("w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    logger.info("Sentiment report written to %s", report_path)

    logger.info(
        "=== X-MAF trial run done: %s S=%.3f Conv=%.3f C=%.3f deception=%s ===",
        ticker, report["composite_score"], report["conviction"],
        report["contradiction_index"], report["deception"]["risk_level"],
    )

    print(f"\nSentiment report for {ticker}:")
    print(f"  composite_score      = {report['composite_score']:+.3f}")
    print(f"  conviction           = {report['conviction']:.3f}")
    print(f"  contradiction_index  = {report['contradiction_index']:.3f}")
    print(f"  deception risk       = {report['deception']['risk_level']}")
    print(f"  headline             = {report['narrative']['headline_claim']}")
    print(f"\nRaw signals  -> {raw_path}")
    print(f"Sentiment    -> {report_path}")
    print(f"Logs         -> {LOG_PATH}")


if __name__ == "__main__":
    main()
