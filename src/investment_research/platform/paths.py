"""Canonical filesystem layout for source, datasets, artifacts, and runtime data."""

from __future__ import annotations

import os
from pathlib import Path


def _configured_root() -> Path:
    configured = os.getenv("INVESTMENT_RESEARCH_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    # <root>/src/investment_research/platform/paths.py -> four levels up.
    return Path(__file__).resolve().parents[3]


WORKTREE_ROOT = _configured_root()
SOURCE_ROOT = WORKTREE_ROOT / "src"
CONFIG_ROOT = WORKTREE_ROOT / "config"
UI_ROOT = WORKTREE_ROOT / "ui"

DATA_ROOT = WORKTREE_ROOT / "data"
DATASETS_ROOT = DATA_ROOT / "datasets"
US_DATASETS_ROOT = DATASETS_ROOT / "us"
INDIA_DATASETS_ROOT = DATASETS_ROOT / "india"
SENTIMENT_DATASETS_ROOT = DATASETS_ROOT / "sentiment"
ALTERNATIVE_DATASETS_ROOT = DATASETS_ROOT / "alternative"
SHARED_DATASETS_ROOT = DATASETS_ROOT / "shared"

ARTIFACTS_ROOT = WORKTREE_ROOT / "artifacts"
MODEL_ARTIFACTS_ROOT = ARTIFACTS_ROOT / "models"
US_MODEL_ARTIFACTS_ROOT = MODEL_ARTIFACTS_ROOT / "us"
INDIA_MODEL_ARTIFACTS_ROOT = MODEL_ARTIFACTS_ROOT / "india"
BACKTEST_ARTIFACTS_ROOT = ARTIFACTS_ROOT / "backtests"
REPORT_ARTIFACTS_ROOT = ARTIFACTS_ROOT / "reports"

RUNTIME_ROOT = WORKTREE_ROOT / "runtime"
CACHE_ROOT = RUNTIME_ROOT / "cache"
LOG_ROOT = RUNTIME_ROOT / "logs"
RUNTIME_REPORT_ROOT = RUNTIME_ROOT / "reports"
RUNTIME_MANIFEST_ROOT = RUNTIME_ROOT / "manifests"
RUNTIME_LABEL_HISTORY_PATH = RUNTIME_ROOT / "decision_history.sqlite"
INDIA_INGESTION_DB_PATH = CACHE_ROOT / "india_ingestion.sqlite"
INDIA_RAW_PAYLOAD_ROOT = CACHE_ROOT / "india_raw"


def ensure_runtime_directories() -> None:
    """Create only writable runtime directories; datasets remain user-managed."""

    for path in (
        CACHE_ROOT,
        LOG_ROOT,
        RUNTIME_REPORT_ROOT,
        RUNTIME_MANIFEST_ROOT,
        INDIA_RAW_PAYLOAD_ROOT,
    ):
        path.mkdir(parents=True, exist_ok=True)
