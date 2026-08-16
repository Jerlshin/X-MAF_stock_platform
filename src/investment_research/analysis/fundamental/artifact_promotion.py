"""Verify that a model artifact was actually allowed to ship.

Training a model does not promote it. A bundle that contains ownership features
must carry evidence that those features passed the point-in-time history,
coverage, walk-forward, and rank-IC gates — and the *reading* of that evidence
has to happen at runtime, every time a model is loaded, or the gate is
decorative.

That is the split this module represents. **Generating** promotion evidence is
research: it needs panels, walk-forward folds, and thresholds. **Verifying** it
is runtime: it needs a file, a schema check, and the willingness to raise. The
verification half lived in `research/panels/ownership_promotion.py`, which is
why loading a model imported the panel-building stack. Research now imports
these back, so there is one definition of what valid evidence means.

Every failure here is an exception, never a warning. An artifact whose evidence
is missing, malformed, for the wrong market, or not passed must not score.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from investment_research.analysis.ownership.model_features import (
    COMMON_OWNERSHIP_MODEL_FEATURES,
    INDIA_OWNERSHIP_MODEL_FEATURES,
    US_OWNERSHIP_MODEL_FEATURES,
)

OWNERSHIP_PROMOTION_SCHEMA = "ownership-promotion-evidence/v1"
OWNERSHIP_PROMOTION_FILENAME = "ownership_promotion_evidence.json"


class OwnershipPromotionError(ValueError):
    """Raised when ownership factors do not have valid promotion evidence."""


def normalize_phase_market(market: str) -> str:
    """Normalise a market for the phase-feature and promotion contracts.

    Deliberately stricter than `contracts.market.normalize_market`: promotion
    evidence names a market in a file that gates scoring, so an unrecognised
    spelling must fail rather than be coerced.
    """

    value = str(market or "").strip().upper()
    if value in {"IN", "INDIA", "NSE"}:
        return "INDIA"
    if value in {"US", "USA", "UNITED_STATES", "UNITED STATES"}:
        return "US"
    raise ValueError(f"Unsupported phase-feature market: {market!r}")


def ownership_feature_columns_for_market(market: str) -> tuple[str, ...]:
    """Return the market-appropriate Phase 6 ownership disclosure columns."""

    normalized = normalize_phase_market(market)
    extensions = (
        INDIA_OWNERSHIP_MODEL_FEATURES
        if normalized == "INDIA"
        else US_OWNERSHIP_MODEL_FEATURES
    )
    return tuple(dict.fromkeys((*COMMON_OWNERSHIP_MODEL_FEATURES, *extensions)))


def read_json_object(path: str | Path, *, description: str) -> dict[str, Any]:
    resolved = Path(path).expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"{description} not found: {resolved}")
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise OwnershipPromotionError(f"Invalid {description} JSON: {resolved}") from exc
    if not isinstance(payload, dict):
        raise OwnershipPromotionError(f"{description} must be a JSON object: {resolved}")
    return payload


def load_ownership_promotion_evidence(
    path: str | Path,
    *,
    expected_market: str | None = None,
    require_passed: bool = True,
) -> dict[str, Any]:
    """Load and strictly validate one ownership-promotion decision."""

    payload = read_json_object(path, description="ownership promotion evidence")
    if payload.get("schema_version") != OWNERSHIP_PROMOTION_SCHEMA:
        raise OwnershipPromotionError(
            f"Unsupported ownership promotion schema: {payload.get('schema_version')!r}"
        )
    try:
        evidence_market = normalize_phase_market(payload.get("market"))
    except ValueError as exc:
        raise OwnershipPromotionError("Ownership promotion evidence has invalid market") from exc
    if expected_market and evidence_market != normalize_phase_market(expected_market):
        raise OwnershipPromotionError(
            f"Ownership promotion evidence market {evidence_market} does not match "
            f"{normalize_phase_market(expected_market)}"
        )
    approved_features = payload.get("ownership_feature_columns")
    if not isinstance(approved_features, list) or not all(
        isinstance(feature, str) for feature in approved_features
    ):
        raise OwnershipPromotionError(
            "Ownership promotion evidence has invalid ownership_feature_columns"
        )
    expected_features = set(ownership_feature_columns_for_market(evidence_market))
    if set(approved_features) != expected_features:
        raise OwnershipPromotionError(
            "Ownership promotion evidence feature contract does not match "
            f"the {evidence_market} Phase 6 ownership family"
        )
    checks = payload.get("checks")
    if not isinstance(checks, Mapping) or not checks:
        raise OwnershipPromotionError("Ownership promotion evidence has no checks")
    all_checks_passed = all(
        isinstance(check, Mapping) and check.get("passed") is True
        for check in checks.values()
    )
    if payload.get("passed") is True and not all_checks_passed:
        raise OwnershipPromotionError(
            "Ownership promotion evidence is inconsistent: passed=true with failed checks"
        )
    if require_passed and payload.get("passed") is not True:
        failed = [
            name
            for name, check in checks.items()
            if not isinstance(check, Mapping) or check.get("passed") is not True
        ]
        raise OwnershipPromotionError(
            f"Ownership promotion gate did not pass; failed checks: {failed}"
        )
    return payload


def validate_artifact_ownership_promotion(
    artifact_dir: str | Path,
    feature_columns: Sequence[str],
    *,
    expected_market: str | None = None,
) -> dict[str, Any] | None:
    """Fail closed when an artifact contains ownership without passed evidence."""

    ownership_features = sorted(
        {str(column) for column in feature_columns if str(column).startswith("ownership_")}
    )
    if not ownership_features:
        return None
    root = Path(artifact_dir).expanduser().resolve()
    evidence = load_ownership_promotion_evidence(
        root / OWNERSHIP_PROMOTION_FILENAME,
        expected_market=expected_market,
        require_passed=True,
    )
    approved_features = set(evidence.get("ownership_feature_columns") or ())
    unapproved = sorted(set(ownership_features) - approved_features)
    if unapproved:
        raise OwnershipPromotionError(
            f"Artifact contains ownership features not covered by promotion evidence: {unapproved}"
        )
    return evidence


__all__ = [
    "OWNERSHIP_PROMOTION_FILENAME",
    "OWNERSHIP_PROMOTION_SCHEMA",
    "OwnershipPromotionError",
    "load_ownership_promotion_evidence",
    "normalize_phase_market",
    "ownership_feature_columns_for_market",
    "read_json_object",
    "validate_artifact_ownership_promotion",
]
