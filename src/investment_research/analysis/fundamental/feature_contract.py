"""Feature-contract validation for LambdaMART runtime scoring."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd

from investment_research.models.fundamental.compare_lambdamart_final_models import DEFAULT_PRIMARY_ARTIFACT_DIR
from investment_research.models.fundamental.ownership_promotion import (
    validate_artifact_ownership_promotion,
)
from investment_research.platform.paths import INDIA_MODEL_ARTIFACTS_ROOT


DEFAULT_LAMBDAMART_FEATURE_COUNT = 73
DEFAULT_REQUIRED_METADATA_COLUMNS = ("query_id", "ticker")
DEFAULT_OPTIONAL_METADATA_COLUMNS = ("rebalance_date", "market", "sector", "query_id_mkt", "query_id_sector")

INDIA_PRIMARY_ARTIFACT_DIR = (
    INDIA_MODEL_ARTIFACTS_ROOT / "fundamental" / "lambdamart_v3_bhavcopy" / "final_model_artifacts_12m"
)
INDIA_LAMBDAMART_FEATURE_COUNT = 54

# A live frame must populate at least this fraction of contract features per row
# before its model score is trustworthy. 42 of the 73 US features are
# sector-relative and go NaN when a sector has fewer than
# MIN_SECTOR_RELATIVE_PEERS members, which puts an unpeered run near 0.42.
MIN_LIVE_FEATURE_COVERAGE = 0.75


@dataclass(frozen=True)
class MarketContractConfig:
    """Artifact location and expected width of one market's feature contract.

    ``snapshot_derivable`` records whether the contract's features can be built
    from ``FundamentalSnapshot`` objects. The US contract is fundamental and can
    be. The India contract is price/technical (momentum, volatility, drawdown,
    delivery) and must come from a price panel, so a snapshot-derived frame would
    satisfy the contract only by filling every column with NaN.
    """

    market: str
    artifact_dir: Path
    expected_feature_count: int
    snapshot_derivable: bool


MARKET_CONTRACT_CONFIGS: dict[str, MarketContractConfig] = {
    "US": MarketContractConfig(
        market="US",
        artifact_dir=Path(DEFAULT_PRIMARY_ARTIFACT_DIR),
        expected_feature_count=DEFAULT_LAMBDAMART_FEATURE_COUNT,
        snapshot_derivable=True,
    ),
    "INDIA": MarketContractConfig(
        market="INDIA",
        artifact_dir=Path(INDIA_PRIMARY_ARTIFACT_DIR),
        expected_feature_count=INDIA_LAMBDAMART_FEATURE_COUNT,
        snapshot_derivable=False,
    ),
}


class LambdamartFeatureContractError(ValueError):
    """Raised when a feature frame cannot satisfy the saved LambdaMART contract."""


@dataclass(frozen=True)
class FeatureContractValidation:
    """Structured validation result for a LambdaMART feature frame."""

    row_count: int
    feature_count: int
    missing_features: tuple[str, ...]
    non_numeric_features: tuple[str, ...]
    missing_metadata: tuple[str, ...]
    duplicate_query_ticker_rows: int
    max_row_missing_fraction: float
    errors: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.errors

    def raise_for_errors(self) -> None:
        if self.errors:
            raise LambdamartFeatureContractError("; ".join(self.errors))


@dataclass(frozen=True)
class FeatureCoverage:
    """How much of a feature contract a frame actually populates."""

    row_count: int
    feature_count: int
    mean_row_coverage: float
    min_row_coverage: float
    all_nan_features: tuple[str, ...]

    def is_sufficient(self, minimum_row_coverage: float = MIN_LIVE_FEATURE_COVERAGE) -> bool:
        return self.row_count > 0 and self.min_row_coverage >= minimum_row_coverage

    def summary(self) -> str:
        return (
            f"rows={self.row_count}, features={self.feature_count}, "
            f"mean_coverage={self.mean_row_coverage:.2f}, "
            f"min_coverage={self.min_row_coverage:.2f}, "
            f"all_nan_features={len(self.all_nan_features)}"
        )


@dataclass(frozen=True)
class LambdamartFeatureContract:
    """Saved feature-column contract expected by final LambdaMART artifacts."""

    feature_columns: tuple[str, ...]
    artifact_dir: Path | None = None
    expected_feature_count: int | None = DEFAULT_LAMBDAMART_FEATURE_COUNT
    required_metadata_columns: tuple[str, ...] = DEFAULT_REQUIRED_METADATA_COLUMNS
    optional_metadata_columns: tuple[str, ...] = DEFAULT_OPTIONAL_METADATA_COLUMNS

    @classmethod
    def from_artifact_dir(
        cls,
        artifact_dir: str | Path = DEFAULT_PRIMARY_ARTIFACT_DIR,
        expected_feature_count: int | None = DEFAULT_LAMBDAMART_FEATURE_COUNT,
        expected_market: str | None = None,
    ) -> "LambdamartFeatureContract":
        """Load the model feature list from an artifact directory."""
        root = Path(artifact_dir)
        feature_path = root / "feature_columns.json"
        if not feature_path.exists():
            raise FileNotFoundError(f"Missing LambdaMART feature contract: {feature_path}")
        feature_columns = json.loads(feature_path.read_text(encoding="utf-8"))
        if not isinstance(feature_columns, list) or not all(isinstance(col, str) for col in feature_columns):
            raise LambdamartFeatureContractError(
                f"Expected feature_columns.json to contain a list of strings: {feature_path}"
            )
        validate_artifact_ownership_promotion(
            root,
            feature_columns,
            expected_market=expected_market,
        )
        return cls(tuple(feature_columns), artifact_dir=root, expected_feature_count=expected_feature_count)

    @classmethod
    def from_feature_columns(
        cls,
        feature_columns: Sequence[str],
        expected_feature_count: int | None = None,
    ) -> "LambdamartFeatureContract":
        """Build a contract directly from an explicit feature-column sequence."""
        return cls(tuple(feature_columns), expected_feature_count=expected_feature_count)

    def validate(self, frame: pd.DataFrame) -> FeatureContractValidation:
        """Validate that a frame has the saved model columns with numeric dtypes."""
        missing_metadata = tuple(col for col in self.required_metadata_columns if col not in frame.columns)
        missing_features = tuple(col for col in self.feature_columns if col not in frame.columns)
        non_numeric_features = tuple(
            col
            for col in self.feature_columns
            if col in frame.columns and not pd.api.types.is_numeric_dtype(frame[col])
        )
        duplicate_rows = 0
        if not missing_metadata:
            duplicate_rows = int(frame.duplicated(subset=list(self.required_metadata_columns)).sum())

        max_missing_fraction = 0.0
        present_features = [col for col in self.feature_columns if col in frame.columns]
        if present_features and not frame.empty:
            max_missing_fraction = float(frame[present_features].isna().mean(axis=1).max())

        errors: list[str] = []
        if self.expected_feature_count is not None and len(self.feature_columns) != self.expected_feature_count:
            errors.append(
                f"Feature contract has {len(self.feature_columns)} columns; "
                f"expected {self.expected_feature_count}"
            )
        if missing_metadata:
            errors.append(f"Missing required metadata columns: {list(missing_metadata)}")
        if missing_features:
            errors.append(f"Missing LambdaMART feature columns: {list(missing_features)}")
        if non_numeric_features:
            errors.append(f"Non-numeric LambdaMART feature columns: {list(non_numeric_features)}")
        if duplicate_rows:
            errors.append(
                "Feature frame has duplicate rows for "
                f"{list(self.required_metadata_columns)}: {duplicate_rows}"
            )

        return FeatureContractValidation(
            row_count=int(len(frame)),
            feature_count=int(len(self.feature_columns)),
            missing_features=missing_features,
            non_numeric_features=non_numeric_features,
            missing_metadata=missing_metadata,
            duplicate_query_ticker_rows=duplicate_rows,
            max_row_missing_fraction=max_missing_fraction,
            errors=tuple(errors),
        )

    def validate_frame(self, frame: pd.DataFrame) -> FeatureContractValidation:
        """Validate a frame and raise a readable error on the first failed contract check."""
        validation = self.validate(frame)
        validation.raise_for_errors()
        return validation

    def measure_coverage(self, frame: pd.DataFrame) -> "FeatureCoverage":
        """Measure how much of the contract a frame actually populates.

        ``align_frame(fill_missing_features=True)`` inserts NaN for any contract
        column the source data could not produce, so a frame can satisfy the
        contract structurally while carrying almost no signal. Coverage is the
        check that distinguishes those two cases.
        """
        present_features = [col for col in self.feature_columns if col in frame.columns]
        feature_count = len(self.feature_columns)
        if not present_features or frame.empty or feature_count == 0:
            return FeatureCoverage(
                row_count=int(len(frame)),
                feature_count=feature_count,
                mean_row_coverage=0.0,
                min_row_coverage=0.0,
                all_nan_features=tuple(self.feature_columns),
            )

        populated = frame[present_features].notna()
        per_row = populated.sum(axis=1) / float(feature_count)
        all_nan = tuple(col for col in present_features if not populated[col].any())
        missing = tuple(col for col in self.feature_columns if col not in frame.columns)
        return FeatureCoverage(
            row_count=int(len(frame)),
            feature_count=feature_count,
            mean_row_coverage=float(per_row.mean()),
            min_row_coverage=float(per_row.min()),
            all_nan_features=tuple(sorted({*all_nan, *missing})),
        )

    def align_frame(
        self,
        frame: pd.DataFrame,
        *,
        fill_missing_features: bool = False,
        include_extra_columns: bool = True,
    ) -> pd.DataFrame:
        """
        Return a copy with metadata first and model features in artifact order.

        `fill_missing_features=True` is intended for the live builder, where a
        feature can be intentionally represented as NaN when the source data is
        unavailable. External callers should usually keep the default strict mode.
        """
        aligned = frame.copy()
        if fill_missing_features:
            for feature in self.feature_columns:
                if feature not in aligned.columns:
                    aligned[feature] = np.nan

        self.validate_frame(aligned)

        metadata_cols = [
            col
            for col in (*self.required_metadata_columns, *self.optional_metadata_columns)
            if col in aligned.columns
        ]
        remainder_cols = []
        if include_extra_columns:
            remainder_cols = [
                col
                for col in aligned.columns
                if col not in metadata_cols and col not in self.feature_columns
            ]
        ordered_cols = metadata_cols + list(self.feature_columns) + remainder_cols
        return aligned[ordered_cols].copy()


_US_MARKET_ALIASES = frozenset({"US", "USA", "UNITED_STATES", "UNITED STATES"})
_INDIA_MARKET_ALIASES = frozenset({"IN", "INDIA", "INDIAN", "NSE"})


def normalize_contract_market(market: str | None) -> str:
    """Normalize a market alias to a key in ``MARKET_CONTRACT_CONFIGS``.

    This is the canonical market normalizer. It lives here rather than in
    ``model_scorer`` so that resolving a feature contract does not require
    importing the XGBoost-backed scoring modules.
    """
    raw = (market or "US").strip().upper().replace("-", "_")
    if raw in _US_MARKET_ALIASES:
        return "US"
    if raw in _INDIA_MARKET_ALIASES:
        return "INDIA"
    raise ValueError(f"Unsupported LambdaMART market: {market!r}")


def get_market_contract_config(market: str | None = "US") -> MarketContractConfig:
    """Return the contract configuration for a market."""
    return MARKET_CONTRACT_CONFIGS[normalize_contract_market(market)]


def load_lambdamart_feature_contract(market: str | None = "US") -> LambdamartFeatureContract:
    """Load the production feature contract for a market.

    US resolves to the 73-column fundamental contract; India resolves to the
    54-column price/technical contract. The two share no feature columns, so
    scoring a frame against the wrong contract cannot be detected by column
    count alone — always resolve through the market.
    """
    config = get_market_contract_config(market)
    return LambdamartFeatureContract.from_artifact_dir(
        config.artifact_dir,
        expected_feature_count=config.expected_feature_count,
        expected_market=config.market,
    )


def load_default_lambdamart_feature_contract() -> LambdamartFeatureContract:
    """Load the current production 73-column US feature contract."""
    return LambdamartFeatureContract.from_artifact_dir(DEFAULT_PRIMARY_ARTIFACT_DIR)
