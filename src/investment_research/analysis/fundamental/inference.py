"""Load a saved model bundle and score a frame with it.

These four operations are what *inference* means for a LambdaMART bundle: read
the manifest, confirm the frame carries every feature the model was trained on,
apply the same cross-sectional transform training applied, and predict.

They were defined inside the training and walk-forward scripts, so scoring a
stock imported the entire training stack — roughly ten thousand lines of
experiment tooling, XGBoost training loops, and dataset builders — to run a
prediction. Moving them here is what lets the runtime forget research exists.

The definitions are unchanged, and research imports them back rather than
keeping copies. That direction matters: if the transform used at inference ever
drifted from the one used at training, every score would be quietly wrong, and
two copies is exactly how that happens.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Iterable

import numpy as np
import pandas as pd

from investment_research.platform.native_runtime import NATIVE_THREAD_COUNT


def load_model_json(path: Path) -> Dict:
    """Read a model manifest or feature-column list, failing closed if absent."""

    if not path.exists():
        raise FileNotFoundError(f"Missing JSON file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def validate_features(df: pd.DataFrame, feature_cols: Iterable[str]) -> None:
    """Refuse to score a frame that is missing any trained feature column.

    Scoring on a subset silently changes what the model sees, so a missing
    column is an error rather than a fillable gap.
    """

    missing = [feature for feature in feature_cols if feature not in df.columns]
    if missing:
        raise ValueError(f"Test dataset is missing model feature columns: {missing}")


def score_frame(model_path: Path, df: pd.DataFrame, feature_cols: list[str]) -> pd.DataFrame:
    """Predict with a saved booster, returning a copy with a `prediction` column."""

    try:
        import xgboost as xgb
    except ImportError as exc:
        raise RuntimeError(
            "xgboost is required for testing. Install it with `pip install xgboost`."
        ) from exc

    model = xgb.Booster(params={"nthread": NATIVE_THREAD_COUNT})
    model.load_model(model_path)
    dmatrix = xgb.DMatrix(df[feature_cols], feature_names=feature_cols)
    scored = df.copy()
    scored["prediction"] = model.predict(dmatrix)
    return scored


def _transform_group(series: pd.Series, mode: str, clip_value: float | None) -> pd.Series:
    values = series.astype(float).replace([np.inf, -np.inf], np.nan)
    if mode == "zscore":
        denom = values.std(ddof=0)
        transformed = values - values.mean()
        if pd.isna(denom) or denom == 0:
            transformed = transformed.where(values.isna(), 0.0)
        else:
            transformed = transformed / denom
    elif mode == "robust_zscore":
        median = values.median()
        mad = (values - median).abs().median()
        denom = mad * 1.4826
        transformed = values - median
        if pd.isna(denom) or denom == 0:
            transformed = transformed.where(values.isna(), 0.0)
        else:
            transformed = transformed / denom
    elif mode == "rank":
        transformed = (values.rank(method="average", pct=True) - 0.5) * 2.0
    else:
        raise ValueError(f"Unsupported cross-sectional preprocessing mode: {mode}")

    if clip_value is not None and clip_value > 0:
        transformed = transformed.clip(lower=-clip_value, upper=clip_value)
    return transformed


def apply_cross_sectional_preprocessing(
    df: pd.DataFrame,
    feature_cols: Iterable[str],
    query_col: str = "query_id",
    mode: str = "none",
    clip_value: float | None = None,
) -> pd.DataFrame:
    """
    Apply Qlib-style cross-sectional feature transforms within each rebalance query.

    The default walk-forward baseline keeps this off. When enabled, each feature
    is transformed only against stocks in the same rebalance period.
    """
    if mode == "none":
        return df
    if mode not in {"zscore", "robust_zscore", "rank"}:
        raise ValueError("mode must be one of: none, zscore, robust_zscore, rank")

    transformed = df.copy()
    usable_features = [feature for feature in feature_cols if feature in transformed.columns]
    for feature in usable_features:
        transformed[feature] = transformed.groupby(query_col, sort=False)[feature].transform(
            lambda series: _transform_group(series, mode=mode, clip_value=clip_value)
        )
    return transformed


__all__ = [
    "apply_cross_sectional_preprocessing",
    "load_model_json",
    "score_frame",
    "validate_features",
]
