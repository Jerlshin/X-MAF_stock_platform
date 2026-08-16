"""Default filesystem locations for runtime stores and model panels.

These are deployment topology, not pipeline logic. They lived in
`orchestration/live_runner.py`, which meant a scheduled ingestion job had to
import the report pipeline just to learn where the snapshot database is — an
upward dependency that existed only because the constant was in the wrong
place.

Every value here is byte-identical to its previous definition. These paths
locate existing databases on operators' machines, so changing one silently
orphans their data.
"""

from __future__ import annotations

from investment_research.platform.paths import (
    CACHE_ROOT,
    INDIA_DATASETS_ROOT,
    RUNTIME_REPORT_ROOT,
    US_DATASETS_ROOT,
)

#: Gen-1 fundamental snapshot cache.
DEFAULT_DB_PATH = str(CACHE_ROOT / "fundamental_agent_live.sqlite")

#: Gen-1 ownership evidence store.
DEFAULT_OWNERSHIP_DB_PATH = str(CACHE_ROOT / "ownership_live.sqlite")

#: Where generated reports are written when a caller does not choose.
DEFAULT_REPORT_DIR = str(RUNTIME_REPORT_ROOT / "orchestrator")

#: Prepared model-feature panels, per market.
DEFAULT_INDIA_MODEL_FEATURE_PANEL = str(
    INDIA_DATASETS_ROOT
    / "lambdamart"
    / "v3_bhavcopy"
    / "training_inputs"
    / "lambdamart_raw_IN_prepared.parquet"
)
DEFAULT_US_MODEL_FEATURE_PANEL = str(
    US_DATASETS_ROOT / "lambdamart" / "v2_sector_regime" / "lambdamart_raw_US.parquet"
)

#: Only India has a promotable panel; the US artifact is quarantined by
#: config/model_safety.json, so it is deliberately absent from this mapping.
DEFAULT_MODEL_FEATURE_PANELS = {
    "INDIA": DEFAULT_INDIA_MODEL_FEATURE_PANEL,
}

__all__ = [
    "DEFAULT_DB_PATH",
    "DEFAULT_INDIA_MODEL_FEATURE_PANEL",
    "DEFAULT_MODEL_FEATURE_PANELS",
    "DEFAULT_OWNERSHIP_DB_PATH",
    "DEFAULT_REPORT_DIR",
    "DEFAULT_US_MODEL_FEATURE_PANEL",
]
