"""Applying a saved calibrator at scoring time.

The calibrator turns a validated ranking signal into historical frequency
metadata. It does not make the LambdaMART score a forecast; it records how often
comparable rank-percentile buckets beat a chosen historical target.

Only the *applying* half lives here, and for the same reason
`analysis/fundamental/inference.py` exists: the bin assignment must be identical
when the bundle is fitted and when it is used, so there is one implementation and
`research/models/calibrator.py` imports it back rather than keeping a copy. A
bucket boundary that differed between fitting and scoring would attach the wrong
historical frequency to every published score, and no training test would
notice.

Fitting the bundle — reading the ensemble prediction parquet, computing per-period
hit rates, Brier scores, the trailing rank-IC gate, and writing the JSON — is
offline work and lives in `research/models/calibrator.py` with its CLI.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable

import numpy as np
import pandas as pd

from investment_research.platform.settings.model_artifacts import DEFAULT_OUTPUT_DIR

#: Where a promoted calibrator bundle is read from at scoring time.
DEFAULT_CALIBRATOR_BUNDLE_PATH = Path(DEFAULT_OUTPUT_DIR) / "calibrator_bundle.json"

#: Number of rank-percentile buckets. Shared with the fitter deliberately: the
#: bundle records its own `bin_count`, but a default that differed between
#: fitting and scoring would silently rebucket every rank.
DEFAULT_BIN_COUNT = 5


def _read_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))

def assign_rank_percentile_bins(
    values: Iterable[float],
    bin_count: int = DEFAULT_BIN_COUNT,
) -> pd.Series:
    """Assign rank-percentile values to stable equal-frequency-style bins."""
    if bin_count < 2:
        raise ValueError("bin_count must be at least 2.")
    series = pd.Series(values, dtype=float)
    bins = np.ceil(series.clip(lower=0.0, upper=1.0) * bin_count).astype("Int64")
    bins = bins.clip(lower=1, upper=bin_count)
    return bins.astype(int)

def load_calibrator_bundle(path: str | Path) -> Dict[str, Any]:
    """Load a saved calibration bundle."""
    return _read_json(Path(path))

def apply_rank_bin_calibrator(
    rank_percentiles: Iterable[float],
    bundle: Dict[str, Any],
) -> pd.Series:
    """Apply a saved rank-percentile bin calibrator to runtime ranks."""
    bins = bundle.get("fitted_parameters", {}).get("bins", [])
    if not bins:
        raise ValueError("Calibrator bundle has no fitted bin parameters.")

    bin_count = int(bundle.get("bin_count", len(bins)))
    probabilities = {int(row["bin_index"]): float(row["hit_rate"]) for row in bins}
    assigned = assign_rank_percentile_bins(rank_percentiles, bin_count=bin_count)
    return assigned.map(probabilities).astype(float).clip(lower=0.0, upper=1.0)


__all__ = [
    "DEFAULT_BIN_COUNT",
    "DEFAULT_CALIBRATOR_BUNDLE_PATH",
    "apply_rank_bin_calibrator",
    "assign_rank_percentile_bins",
    "load_calibrator_bundle",
]
