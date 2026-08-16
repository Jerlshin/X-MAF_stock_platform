"""Runtime ensemble scoring for LambdaMART-backed fundamental rankings."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict

import pandas as pd

from investment_research.platform.paths import INDIA_MODEL_ARTIFACTS_ROOT, WORKTREE_ROOT

from investment_research.models.fundamental.compare_lambdamart_final_models import (
    DEFAULT_CHALLENGER_ARTIFACT_DIR,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_PRIMARY_ARTIFACT_DIR,
    build_ensemble_predictions,
)
from investment_research.agents.fundamental.lambdamart_feature_contract import normalize_contract_market
from investment_research.agents.fundamental.offline_calibrator import (
    DEFAULT_CALIBRATOR_BUNDLE_PATH,
    load_calibrator_bundle,
)
from investment_research.models.fundamental.test_lambdamart_final_model import (
    _load_json,
    _score_frame,
    _validate_features,
)
from investment_research.models.fundamental.train_lambdamart_walk_forward import apply_cross_sectional_preprocessing
from investment_research.models.fundamental.ownership_promotion import (
    validate_artifact_ownership_promotion,
)


DEFAULT_ENSEMBLE_VALIDATION_SUMMARY = (
    Path(DEFAULT_OUTPUT_DIR) / "ensemble_validation_summary.json"
)
_INDIA_LAMBDAMART_ARTIFACTS = (
    INDIA_MODEL_ARTIFACTS_ROOT / "fundamental" / "lambdamart_v3_bhavcopy"
)
DEFAULT_INDIA_PRIMARY_ARTIFACT_DIR = _INDIA_LAMBDAMART_ARTIFACTS / "final_model_artifacts_12m"
DEFAULT_INDIA_CHALLENGER_ARTIFACT_DIR = _INDIA_LAMBDAMART_ARTIFACTS / "final_model_artifacts_blended"
DEFAULT_INDIA_OUTPUT_DIR = _INDIA_LAMBDAMART_ARTIFACTS / "final_model_comparison"
DEFAULT_INDIA_ENSEMBLE_VALIDATION_SUMMARY = (
    Path(DEFAULT_INDIA_OUTPUT_DIR) / "ensemble_validation_summary.json"
)
ENSEMBLE_OUTPUT_FIELDS = [
    "model_score_12m",
    "model_score_blend",
    "model_rank_12m",
    "model_rank_blend",
    "model_ensemble_score",
    "model_ensemble_rank",
    "model_rank_gap",
    "model_consensus_flag",
    "model_disagreement_flag",
    "model_confidence_bucket",
    "model_ensemble_method",
    "model_artifact_versions",
    "model_regime_gate_pass",
]
_USE_MARKET_DEFAULT = object()


@dataclass(frozen=True)
class MarketModelConfig:
    """Artifact paths and labels for one market's production LambdaMART ensemble."""

    market: str
    primary_artifact_dir: Path
    challenger_artifact_dir: Path
    ensemble_summary_path: Path
    calibrator_bundle_path: Path | None
    primary_name: str
    challenger_name: str


MARKET_MODEL_CONFIGS = {
    "US": MarketModelConfig(
        market="US",
        primary_artifact_dir=Path(DEFAULT_PRIMARY_ARTIFACT_DIR),
        challenger_artifact_dir=Path(DEFAULT_CHALLENGER_ARTIFACT_DIR),
        ensemble_summary_path=Path(DEFAULT_ENSEMBLE_VALIDATION_SUMMARY),
        calibrator_bundle_path=Path(DEFAULT_CALIBRATOR_BUNDLE_PATH),
        primary_name="main_12m",
        challenger_name="challenger_blended",
    ),
    "INDIA": MarketModelConfig(
        market="INDIA",
        primary_artifact_dir=Path(DEFAULT_INDIA_PRIMARY_ARTIFACT_DIR),
        challenger_artifact_dir=Path(DEFAULT_INDIA_CHALLENGER_ARTIFACT_DIR),
        ensemble_summary_path=Path(DEFAULT_INDIA_ENSEMBLE_VALIDATION_SUMMARY),
        calibrator_bundle_path=None,
        primary_name="india_12m",
        challenger_name="india_blended",
    ),
}


def normalize_model_market(market: str | None) -> str:
    """Normalize API/UI market aliases to scorer configuration keys.

    Delegates to the feature-contract normalizer so market aliases have a single
    definition shared by contract resolution and model scoring.
    """
    return normalize_contract_market(market)


def get_market_model_config(market: str | None = "US") -> MarketModelConfig:
    """Return the production model artifact configuration for a market."""
    normalized = normalize_model_market(market)
    return MARKET_MODEL_CONFIGS[normalized]


@dataclass(frozen=True)
class ModelBundle:
    """Loaded metadata needed to score one final LambdaMART bundle."""

    name: str
    artifact_dir: Path
    manifest: Dict
    feature_cols: list[str]
    model_path: Path
    query_col: str
    date_col: str
    preprocessing: Dict


def _load_bundle(
    artifact_dir: Path,
    name: str,
    *,
    expected_market: str | None = None,
) -> ModelBundle:
    manifest = _load_json(artifact_dir / "final_model_manifest.json")
    feature_cols = _load_json(artifact_dir / "feature_columns.json")
    validate_artifact_ownership_promotion(
        artifact_dir,
        feature_cols,
        expected_market=expected_market,
    )
    configured_model_path = Path(manifest["canonical_model_path"])
    if configured_model_path.is_absolute():
        model_path = configured_model_path
    else:
        # Older artifact manifests stored worktree-relative paths. Runtime
        # scoring must not depend on the process working directory, so prefer
        # the model beside the manifest and retain the worktree-relative form
        # only as a compatibility fallback.
        bundle_member = artifact_dir / configured_model_path.name
        worktree_member = WORKTREE_ROOT / configured_model_path
        model_path = bundle_member if bundle_member.exists() else worktree_member
    return ModelBundle(
        name=name,
        artifact_dir=artifact_dir,
        manifest=manifest,
        feature_cols=feature_cols,
        model_path=model_path,
        query_col=manifest.get("query_col", "query_id"),
        date_col=manifest.get("date_col", "rebalance_date"),
        preprocessing=manifest.get("preprocessing", {}),
    )


def _read_selected_method(summary_path: Path) -> str:
    if not summary_path.exists():
        raise FileNotFoundError(f"Missing ensemble validation summary: {summary_path}")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    selected_method = summary.get("selected_method")
    if not selected_method:
        raise ValueError(f"Ensemble validation summary has no selected_method: {summary_path}")
    return str(selected_method)


def _load_optional_calibrator_bundle(bundle_path: str | Path | None) -> Dict | None:
    if bundle_path is None:
        return None
    path = Path(bundle_path)
    if not path.exists():
        return None
    bundle = load_calibrator_bundle(path)
    if not isinstance(bundle, dict):
        raise ValueError(f"Calibrator bundle is not a JSON object: {path}")
    return bundle


def _prepare_for_bundle(frame: pd.DataFrame, bundle: ModelBundle) -> pd.DataFrame:
    _validate_features(frame, bundle.feature_cols)
    if bundle.query_col not in frame.columns:
        raise ValueError(f"Feature frame is missing query column: {bundle.query_col}")

    prepared = frame.copy()
    prepared[bundle.query_col] = prepared[bundle.query_col].astype(str)
    preprocessing = bundle.preprocessing
    mode = preprocessing.get("mode", "none")
    clip_value = preprocessing.get("clip_value")
    if mode != "none":
        prepared = apply_cross_sectional_preprocessing(
            prepared,
            bundle.feature_cols,
            query_col=bundle.query_col,
            mode=mode,
            clip_value=clip_value,
        )
    return prepared


def _confidence_bucket(ensemble_rank: float, rank_gap: float, rank_12m: float, rank_blend: float) -> str:
    if rank_12m < 0.40 and rank_blend < 0.40:
        return "AVOID"
    if rank_gap < 0.15 and ensemble_rank > 0.70:
        return "HIGH"
    if rank_gap < 0.30 or ensemble_rank > 0.55:
        return "MEDIUM"
    return "LOW"


class ModelScoringService:
    """Score a LambdaMART-compatible stock universe with the validated ensemble."""

    def __init__(
        self,
        primary_artifact_dir: str | Path | None = None,
        challenger_artifact_dir: str | Path | None = None,
        ensemble_summary_path: str | Path | None = None,
        calibrator_bundle_path: Any = _USE_MARKET_DEFAULT,
        primary_name: str | None = None,
        challenger_name: str | None = None,
        market: str | None = "US",
    ) -> None:
        config = get_market_model_config(market)
        self.market = config.market
        resolved_calibrator_bundle_path = (
            config.calibrator_bundle_path
            if calibrator_bundle_path is _USE_MARKET_DEFAULT
            else calibrator_bundle_path
        )

        self.primary = _load_bundle(
            Path(primary_artifact_dir or config.primary_artifact_dir),
            primary_name or config.primary_name,
            expected_market=config.market,
        )
        self.challenger = _load_bundle(
            Path(challenger_artifact_dir or config.challenger_artifact_dir),
            challenger_name or config.challenger_name,
            expected_market=config.market,
        )
        if self.primary.query_col != self.challenger.query_col:
            raise ValueError(
                f"Model query columns differ: {self.primary.query_col} vs {self.challenger.query_col}"
            )
        if self.primary.date_col != self.challenger.date_col:
            raise ValueError(
                f"Model date columns differ: {self.primary.date_col} vs {self.challenger.date_col}"
            )

        self.query_col = self.primary.query_col
        self.date_col = self.primary.date_col
        self.selected_method = _read_selected_method(Path(ensemble_summary_path or config.ensemble_summary_path))
        self.artifact_versions = {
            "primary": self.primary.manifest.get("model_version"),
            "challenger": self.challenger.manifest.get("model_version"),
        }
        self.calibrator_bundle = _load_optional_calibrator_bundle(resolved_calibrator_bundle_path)

    @classmethod
    def for_market(cls, market: str | None = "US") -> "ModelScoringService":
        """Build a scorer using the production artifact bundle for a market."""
        return cls(market=market)

    def score_universe(self, feature_frame: pd.DataFrame, id_col: str = "ticker") -> pd.DataFrame:
        """Return one row per stock with runtime model and ensemble fields."""
        if id_col not in feature_frame.columns:
            raise ValueError(f"Feature frame is missing id column: {id_col}")

        primary_prepared = _prepare_for_bundle(feature_frame, self.primary)
        challenger_prepared = _prepare_for_bundle(feature_frame, self.challenger)
        primary_scored = _score_frame(
            self.primary.model_path,
            primary_prepared,
            self.primary.feature_cols,
        ).rename(columns={"prediction": "model_score_12m"})
        challenger_scored = _score_frame(
            self.challenger.model_path,
            challenger_prepared,
            self.challenger.feature_cols,
        ).rename(columns={"prediction": "model_score_blend"})

        keep_cols = [self.query_col, id_col, "model_score_12m"]
        if self.date_col in primary_scored.columns:
            keep_cols.insert(1, self.date_col)
        scored = primary_scored[keep_cols].merge(
            challenger_scored[[self.query_col, id_col, "model_score_blend"]],
            on=[self.query_col, id_col],
            how="inner",
            validate="one_to_one",
        )
        ensemble_scored, method_columns = build_ensemble_predictions(
            scored,
            "model_score_12m",
            "model_score_blend",
            query_col=self.query_col,
        )
        if self.selected_method not in method_columns:
            raise ValueError(
                f"Selected ensemble method {self.selected_method!r} is not supported. "
                f"Available methods: {sorted(method_columns)}"
            )

        ensemble_col = method_columns[self.selected_method]
        ensemble_scored["model_rank_12m"] = ensemble_scored["rank_norm_primary"]
        ensemble_scored["model_rank_blend"] = ensemble_scored["rank_norm_challenger"]
        ensemble_scored["model_ensemble_score"] = ensemble_scored[ensemble_col]
        ensemble_scored["model_ensemble_rank"] = (
            ensemble_scored.groupby(self.query_col, sort=False)["model_ensemble_score"]
            .rank(method="average", ascending=True, pct=True)
            .astype(float)
        )
        ensemble_scored["model_rank_gap"] = (
            ensemble_scored["model_rank_12m"] - ensemble_scored["model_rank_blend"]
        ).abs()
        ensemble_scored["model_consensus_flag"] = (
            (ensemble_scored["model_rank_12m"] > 0.75)
            & (ensemble_scored["model_rank_blend"] > 0.75)
        )
        ensemble_scored["model_disagreement_flag"] = ensemble_scored["model_rank_gap"] > 0.30
        ensemble_scored["model_confidence_bucket"] = [
            _confidence_bucket(
                float(row.model_ensemble_rank),
                float(row.model_rank_gap),
                float(row.model_rank_12m),
                float(row.model_rank_blend),
            )
            for row in ensemble_scored.itertuples(index=False)
        ]
        ensemble_scored["model_ensemble_method"] = self.selected_method
        ensemble_scored["model_artifact_versions"] = [
            dict(self.artifact_versions) for _ in range(len(ensemble_scored))
        ]
        ensemble_scored["model_regime_gate_pass"] = (
            self.calibrator_bundle.get("model_regime_gate_pass")
            if self.calibrator_bundle is not None
            else None
        )

        output_cols = [self.query_col, id_col]
        if self.date_col in ensemble_scored.columns:
            output_cols.insert(1, self.date_col)
        output_cols.extend(ENSEMBLE_OUTPUT_FIELDS)
        return ensemble_scored[output_cols].sort_values(
            [self.query_col, "model_ensemble_rank"],
            ascending=[True, False],
        ).reset_index(drop=True)
