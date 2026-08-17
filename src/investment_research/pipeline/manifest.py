"""Versioned, canonical scoring-input snapshots.

This module owns the *write* half of the reproducibility spine: the serialized
bundle schemas, the canonical digest, and manifest build/save/load. Rebuilding
a runnable state from a stored manifest is `pipeline/replay.py`, which imports
this one and is never imported by it.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from investment_research.platform.paths import RUNTIME_MANIFEST_ROOT


# Defined in contracts/versions.py so the full set can be enumerated and
# pinned; re-exported here because callers have always imported them from this
# module.
from investment_research.contracts.versions import (
    CONFIDENCE_POLICY_VERSION,
    FUNDAMENTAL_SCORE_POLICY_VERSION,
    LABEL_POLICY_VERSION,
    MANIFEST_SCHEMA_VERSION,
    MANIFEST_SCHEMA_VERSION_V2,
    SCORE_POLICY_VERSION,
    SCORING_INPUT_SCHEMA_VERSION,
    SCORING_INPUT_SCHEMA_VERSION_V2,
)


def _jsonable(value: Any) -> Any:
    """Convert supported runtime values to deterministic JSON primitives."""

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (datetime, date, pd.Timestamp)):
        resolved = value.to_pydatetime() if isinstance(value, pd.Timestamp) else value
        if isinstance(resolved, datetime) and resolved.tzinfo is None:
            resolved = resolved.replace(tzinfo=timezone.utc)
        return resolved.isoformat()
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except (TypeError, ValueError):
            pass
    if hasattr(value, "model_dump"):
        try:
            return _jsonable(value.model_dump(mode="json"))
        except TypeError:
            return _jsonable(value.model_dump())
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, dict):
        return {
            str(key): _jsonable(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        if isinstance(value, set):
            items = sorted(items, key=str)
        return [_jsonable(item) for item in items]
    return str(value)


def canonical_json(value: Any) -> str:
    return json.dumps(
        _jsonable(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def content_digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def frame_to_payload(frame: Any | None) -> dict[str, Any] | None:
    if frame is None:
        return None
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("snapshot frames must be pandas DataFrame instances")
    return {
        "columns": [str(column) for column in frame.columns],
        "index": [_jsonable(item) for item in frame.index.tolist()],
        "index_name": str(frame.index.name) if frame.index.name is not None else None,
        "data": [
            [_jsonable(item) for item in row]
            for row in frame.itertuples(index=False, name=None)
        ],
    }


#: Key under which `load_manifest` passes the bundle sub-object exactly as it
#: was read from disk into pydantic's validation context.
STORED_BUNDLE_CONTEXT_KEY = "stored_bundle_payload"


def _assert_bundle_digest(bundle: BaseModel, expected: str, info: ValidationInfo) -> None:
    """Check a bundle against its recorded digest, hashing the bytes on disk.

    `bundle_digest` is written as the digest of the bundle **as serialised at
    the time of the run**. Re-deriving it from the parsed model instead hashes
    a different object whenever the schema has since gained a field: pydantic
    fills the new field with its default, that default lands in the dump, and
    the digest can never match again. `ScoringInputBundleV2` gained
    `price_frames`, `benchmark_price_frame`, `company_profiles`, and three
    `enable_*` flags without a schema-version bump, which permanently locked
    out every v2.0 manifest written before that change — including one in the
    committed replay corpus.

    Hashing the stored payload fixes that and is the stronger check of the two:
    it verifies the bytes a reader actually loaded rather than a reconstruction
    of them. It is also digest-neutral for anything written from here on, since
    a freshly built manifest serialises every field it declares — so no schema
    version changes and no new manifest's digest moves.

    The context is absent when a manifest is constructed in memory (the build
    path), where the model *is* the authority; there the full dump is used.
    """

    stored = (info.context or {}).get(STORED_BUNDLE_CONTEXT_KEY)
    payload = stored if isinstance(stored, dict) else bundle.model_dump(mode="json")
    actual = content_digest(payload)
    if actual != expected:
        raise ValueError(f"manifest bundle digest mismatch: expected {expected}, got {actual}")


class ScoringInputBundleV1(BaseModel):
    """All raw and expensive derived evidence required for offline replay."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = SCORING_INPUT_SCHEMA_VERSION
    as_of_date: str
    market: str
    horizon: str
    tickers: list[str]
    sentiment_lookback_days: int = Field(ge=1, le=30)
    fundamental_snapshots: list[dict[str, Any]] = Field(default_factory=list)
    fundamental_peer_snapshots: list[dict[str, Any]] = Field(default_factory=list)
    text_corpus_stream: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    ownership_overlays: dict[str, dict[str, Any]] = Field(default_factory=dict)
    regime_price_frame: dict[str, Any] | None = None
    regime_vix_frame: dict[str, Any] | None = None
    regime_macro_frame: dict[str, Any] | None = None
    model_feature_frame: dict[str, Any] | None = None
    precomputed_fundamental_outputs: list[dict[str, Any]] = Field(default_factory=list)
    precomputed_sentiment_outputs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    precomputed_regime_output: dict[str, Any] | None = None
    recommendation_evidence_context: dict[str, Any] = Field(default_factory=dict)
    ingestion_status: dict[str, Any] = Field(default_factory=dict)
    source_status: dict[str, Any] = Field(default_factory=dict)
    news_digest: dict[str, Any] = Field(default_factory=dict)
    component_hashes: dict[str, dict[str, str]] = Field(default_factory=dict)
    evidence_digests: dict[str, str] = Field(default_factory=dict)
    published_labels: dict[str, str] = Field(default_factory=dict)
    label_policy_reasons: dict[str, str] = Field(default_factory=dict)
    explanations: dict[str, dict[str, Any]] = Field(default_factory=dict)
    policy_versions: dict[str, str] = Field(
        default_factory=lambda: {
            "fundamental_score": FUNDAMENTAL_SCORE_POLICY_VERSION,
            "score": SCORE_POLICY_VERSION,
            "confidence": CONFIDENCE_POLICY_VERSION,
            "label": LABEL_POLICY_VERSION,
        }
    )


class RunManifestV1(BaseModel):
    """Tamper-evident manifest containing one immutable scoring bundle."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = MANIFEST_SCHEMA_VERSION
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source_run_id: str
    bundle_digest: str
    expected_scoring_digest: str
    bundle: ScoringInputBundleV1

    @model_validator(mode="after")
    def _verify_bundle_digest(self, info: ValidationInfo) -> "RunManifestV1":
        _assert_bundle_digest(self.bundle, self.bundle_digest, info)
        return self


class ScoringInputBundleV2(ScoringInputBundleV1):
    """India-aware scoring bundle; v1 remains readable for old replays."""

    schema_version: Literal["2.0"] = SCORING_INPUT_SCHEMA_VERSION_V2
    india_coverage: dict[str, Any] = Field(default_factory=dict)
    price_frames: dict[str, dict[str, Any]] = Field(default_factory=dict)
    benchmark_price_frame: dict[str, Any] | None = None
    company_profiles: dict[str, dict[str, Any]] = Field(default_factory=dict)
    enable_capital_returns: bool = False
    enable_valuation: bool = False
    enable_phase8_analysis: bool = False


class RunManifestV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["2.0"] = MANIFEST_SCHEMA_VERSION_V2
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source_run_id: str
    bundle_digest: str
    expected_scoring_digest: str
    bundle: ScoringInputBundleV2

    @model_validator(mode="after")
    def _verify_bundle_digest(self, info: ValidationInfo) -> "RunManifestV2":
        _assert_bundle_digest(self.bundle, self.bundle_digest, info)
        return self


def _model_payload(value: Any) -> dict[str, Any]:
    payload = _jsonable(value)
    return dict(payload) if isinstance(payload, dict) else {"value": payload}


def canonical_scoring_payload(state: dict[str, Any]) -> dict[str, Any]:
    """Return the stable recommendation fields used by determinism checks."""

    rows = []
    for recommendation in state.get("combined_recommendations", []) or []:
        payload = _model_payload(recommendation)
        rows.append(
            {
                key: payload.get(key)
                for key in (
                    "ticker",
                    "alpha_score",
                    "raw_score",
                    "combined_score",
                    "raw_label",
                    "published_label",
                    "final_label",
                    "score_contributions",
                    "confidence_assessment",
                    "adjusted_confidence",
                    "boundary_distances",
                    "near_boundary",
                    "label_policy_reason",
                )
            }
        )
    rows.sort(key=lambda item: str(item.get("ticker") or ""))
    return {
        "as_of_date": state.get("as_of_date"),
        "market": state.get("market"),
        "horizon": state.get("horizon"),
        "recommendations": rows,
    }


def _ticker_frame_payload(frame: Any | None, ticker: str) -> Any:
    if frame is None:
        return None
    if not isinstance(frame, pd.DataFrame):
        return _jsonable(frame)
    if "ticker" not in frame.columns:
        return frame_to_payload(frame)
    mask = frame["ticker"].astype(str).str.upper() == ticker.upper()
    return frame_to_payload(frame.loc[mask].copy())


def component_hashes_for_ticker(state: dict[str, Any], ticker: str) -> dict[str, str]:
    requested = [
        _model_payload(item)
        for item in state.get("fundamental_snapshots", []) or []
        if str(getattr(item, "ticker", "")).upper() == ticker.upper()
    ]
    peers = [_model_payload(item) for item in state.get("fundamental_peer_snapshots", []) or []]
    peers.sort(key=lambda item: str(item.get("ticker") or ""))
    signals = [
        _model_payload(item)
        for item in (state.get("text_corpus_stream", {}) or {}).get(ticker, [])
    ]
    ownership = _model_payload((state.get("ownership_overlays", {}) or {}).get(ticker))
    def frame_or_value(value: Any) -> Any:
        return frame_to_payload(value) if isinstance(value, pd.DataFrame) else _jsonable(value)

    regime = {
        "price": frame_or_value(state.get("regime_price_frame")),
        "vix": frame_or_value(state.get("regime_vix_frame")),
        "macro": frame_or_value(state.get("regime_macro_frame")),
    }
    return {
        "fundamental": content_digest(requested),
        "peer_universe": content_digest(peers),
        "news": content_digest(signals),
        "ownership": content_digest(ownership),
        "regime": content_digest(regime),
        "model": content_digest(_ticker_frame_payload(state.get("model_feature_frame"), ticker)),
        "policy": content_digest(
            {
                "fundamental_score": FUNDAMENTAL_SCORE_POLICY_VERSION,
                "score": SCORE_POLICY_VERSION,
                "confidence": CONFIDENCE_POLICY_VERSION,
                "label": LABEL_POLICY_VERSION,
            }
        ),
    }


def evidence_digest_for_ticker(state: dict[str, Any], ticker: str) -> str:
    return content_digest(component_hashes_for_ticker(state, ticker))


def build_manifest(
    state: dict[str, Any],
    *,
    source_status: dict[str, Any],
) -> RunManifestV2:
    component_hashes = {
        ticker: component_hashes_for_ticker(state, ticker)
        for ticker in state.get("tickers", []) or []
    }
    evidence_digests = {
        ticker: content_digest(hashes) for ticker, hashes in component_hashes.items()
    }
    recommendations = {
        str(getattr(item, "ticker", "")): item
        for item in state.get("combined_recommendations", []) or []
    }
    bundle = ScoringInputBundleV2(
        as_of_date=str(state.get("as_of_date") or ""),
        market=str(state.get("market") or ""),
        horizon=str(state.get("horizon") or ""),
        tickers=[str(item) for item in state.get("tickers", []) or []],
        sentiment_lookback_days=int(state.get("sentiment_lookback_days", 7)),
        fundamental_snapshots=[
            _model_payload(item) for item in state.get("fundamental_snapshots", []) or []
        ],
        fundamental_peer_snapshots=[
            _model_payload(item)
            for item in state.get("fundamental_peer_snapshots", []) or []
        ],
        text_corpus_stream={
            str(ticker): [_model_payload(item) for item in signals]
            for ticker, signals in (state.get("text_corpus_stream", {}) or {}).items()
        },
        ownership_overlays={
            str(ticker): _model_payload(item)
            for ticker, item in (state.get("ownership_overlays", {}) or {}).items()
        },
        regime_price_frame=frame_to_payload(state.get("regime_price_frame")),
        regime_vix_frame=frame_to_payload(state.get("regime_vix_frame")),
        regime_macro_frame=frame_to_payload(state.get("regime_macro_frame")),
        model_feature_frame=frame_to_payload(state.get("model_feature_frame")),
        price_frames={
            str(ticker): frame_to_payload(frame) or {}
            for ticker, frame in sorted((state.get("price_frames", {}) or {}).items())
            if isinstance(frame, pd.DataFrame)
        },
        benchmark_price_frame=frame_to_payload(state.get("benchmark_price_frame")),
        company_profiles=_jsonable(state.get("company_profiles", {}) or {}),
        enable_capital_returns=bool(state.get("enable_capital_returns", False)),
        enable_valuation=bool(state.get("enable_valuation", False)),
        enable_phase8_analysis=bool(state.get("enable_phase8_analysis", False)),
        precomputed_fundamental_outputs=[
            _model_payload(item) for item in state.get("fundamental_outputs", []) or []
        ],
        precomputed_sentiment_outputs={
            str(ticker): _model_payload(item)
            for ticker, item in (state.get("sentiment_outputs", {}) or {}).items()
        },
        precomputed_regime_output=(
            _model_payload(state.get("regime_output"))
            if state.get("regime_output") is not None
            else None
        ),
        recommendation_evidence_context=_jsonable(
            state.get("recommendation_evidence_context", {}) or {}
        ),
        ingestion_status=_jsonable(state.get("ingestion_status", {}) or {}),
        source_status=_jsonable(source_status),
        news_digest=_jsonable(state.get("news_digest", {}) or {}),
        component_hashes=component_hashes,
        evidence_digests=evidence_digests,
        published_labels={
            ticker: str(
                getattr(item, "published_label", None)
                or getattr(item, "final_label", "")
            )
            for ticker, item in recommendations.items()
        },
        label_policy_reasons={
            ticker: str(getattr(item, "label_policy_reason", "") or "")
            for ticker, item in recommendations.items()
        },
        explanations={
            ticker: {
                "text": str(getattr(item, "explanation", "") or ""),
                "source": str(getattr(item, "explanation_source", "deterministic") or ""),
                "model": getattr(item, "explanation_model", None),
            }
            for ticker, item in recommendations.items()
        },
        india_coverage=_jsonable(source_status.get("india_ingestion") or {}),
    )
    bundle_payload = bundle.model_dump(mode="json")
    return RunManifestV2(
        source_run_id=str(state.get("run_id") or ""),
        bundle_digest=content_digest(bundle_payload),
        expected_scoring_digest=content_digest(canonical_scoring_payload(state)),
        bundle=bundle,
    )


def save_manifest(
    manifest: RunManifestV1 | RunManifestV2,
    path: str | Path | None = None,
) -> Path:
    output = (
        Path(path)
        if path is not None
        else RUNTIME_MANIFEST_ROOT / f"{manifest.source_run_id}.manifest.json"
    )
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(
            manifest.model_dump(mode="json"),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return output


def load_manifest(path: str | Path) -> RunManifestV1 | RunManifestV2:
    payload = json.loads(Path(path).expanduser().resolve().read_text(encoding="utf-8"))
    # The bundle as stored is what `bundle_digest` was computed over, so it is
    # what the digest must be checked against. See `_assert_bundle_digest`.
    context = {STORED_BUNDLE_CONTEXT_KEY: payload.get("bundle")}
    if str(payload.get("schema_version") or "1.0") == "1.0":
        return RunManifestV1.model_validate(payload, context=context)
    return RunManifestV2.model_validate(payload, context=context)


