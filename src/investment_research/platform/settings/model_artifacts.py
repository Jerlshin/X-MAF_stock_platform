"""Where saved model bundles live on disk.

Runtime needs these to *load* a model; training needs them to *write* one. They
were declared inside `research/models/compare_lambdamart_final_models.py`, so
scoring a stock imported the model-comparison harness — and with it the
training stack — purely to learn a directory name.

They are deployment topology, exactly like the database paths beside them, and
every value is byte-identical to its previous definition: these directories
hold model bundles on operators' machines.
"""

from __future__ import annotations

from investment_research.platform.paths import US_DATASETS_ROOT, US_MODEL_ARTIFACTS_ROOT

US_LAMBDAMART_DATA_ROOT = US_DATASETS_ROOT / "lambdamart" / "v2_sector_regime"
US_LAMBDAMART_ARTIFACT_ROOT = (
    US_MODEL_ARTIFACTS_ROOT / "fundamental" / "lambdamart_v2_sector_regime"
)

#: The promoted US bundle.
DEFAULT_PRIMARY_ARTIFACT_DIR = US_LAMBDAMART_ARTIFACT_ROOT / "final_model_artifacts_12m"

#: The challenger evaluated against it.
DEFAULT_CHALLENGER_ARTIFACT_DIR = (
    US_LAMBDAMART_ARTIFACT_ROOT / "final_model_artifacts_blended"
)

#: Where comparison output and the ensemble calibration bundle are written.
DEFAULT_OUTPUT_DIR = US_LAMBDAMART_ARTIFACT_ROOT / "final_model_comparison"

#: The held-out panel the comparison harness scores. Training-side only.
DEFAULT_TEST_DATA = US_LAMBDAMART_DATA_ROOT / "lambdamart_test.parquet"

__all__ = [
    "DEFAULT_CHALLENGER_ARTIFACT_DIR",
    "DEFAULT_OUTPUT_DIR",
    "DEFAULT_PRIMARY_ARTIFACT_DIR",
    "DEFAULT_TEST_DATA",
    "US_LAMBDAMART_ARTIFACT_ROOT",
    "US_LAMBDAMART_DATA_ROOT",
]
