"""Versioned, canonical scoring-input snapshots and replay helpers."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, fields, is_dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from investment_research.contracts.fundamentals import (
    FundamentalAgentOutput,
    FundamentalSnapshot,
)
from investment_research.analysis.ownership.signals import OwnershipRiskOverlay
from investment_research.contracts.regime import RegimeNodeOutput
from investment_research.platform.paths import RUNTIME_MANIFEST_ROOT
from investment_research.contracts.evidence import IngestedSignal
from investment_research.contracts.sentiment import (
    SentimentAlphaFactor,
)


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


def frame_from_payload(payload: dict[str, Any] | None) -> pd.DataFrame | None:
    if payload is None:
        return None
    frame = pd.DataFrame(payload.get("data", []), columns=payload.get("columns", []))
    raw_index = list(payload.get("index", []))
    if raw_index:
        parsed_index = pd.to_datetime(raw_index, errors="coerce", utc=True)
        if not parsed_index.isna().all():
            frame.index = parsed_index
        else:
            frame.index = raw_index
        frame.index.name = payload.get("index_name")
    for column in frame.columns:
        lowered = str(column).lower()
        if "date" in lowered or "timestamp" in lowered or lowered.endswith("_at"):
            parsed = pd.to_datetime(frame[column], errors="coerce", utc=True)
            if not parsed.isna().all():
                frame[column] = parsed
    return frame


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
    def _verify_bundle_digest(self) -> "RunManifestV1":
        actual = content_digest(self.bundle.model_dump(mode="json"))
        if actual != self.bundle_digest:
            raise ValueError(
                f"manifest bundle digest mismatch: expected {self.bundle_digest}, got {actual}"
            )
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
    def _verify_bundle_digest(self) -> "RunManifestV2":
        actual = content_digest(self.bundle.model_dump(mode="json"))
        if actual != self.bundle_digest:
            raise ValueError(
                f"manifest bundle digest mismatch: expected {self.bundle_digest}, got {actual}"
            )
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
    if str(payload.get("schema_version") or "1.0") == "1.0":
        return RunManifestV1.model_validate(payload)
    return RunManifestV2.model_validate(payload)


def _fundamental_output_from_payload(payload: dict[str, Any]) -> FundamentalAgentOutput:
    allowed = {item.name for item in fields(FundamentalAgentOutput)}
    values = {key: value for key, value in payload.items() if key in allowed}
    values["top_drivers"] = [
        (str(item[0]), float(item[1]))
        for item in values.get("top_drivers", [])
        if isinstance(item, (list, tuple)) and len(item) == 2
    ]
    return FundamentalAgentOutput(**values)


def state_from_manifest(manifest: RunManifestV1 | RunManifestV2, *, run_id: str) -> dict[str, Any]:
    bundle = manifest.bundle
    state = {
        "run_id": run_id,
        "as_of_date": bundle.as_of_date,
        "horizon": bundle.horizon,
        "market": bundle.market,
        "tickers": list(bundle.tickers),
        "sentiment_lookback_days": bundle.sentiment_lookback_days,
        "fundamental_snapshots": [
            FundamentalSnapshot.from_dict(dict(item))
            for item in bundle.fundamental_snapshots
        ],
        "fundamental_peer_snapshots": [
            FundamentalSnapshot.from_dict(dict(item))
            for item in bundle.fundamental_peer_snapshots
        ],
        "text_corpus_stream": {
            ticker: [IngestedSignal.model_validate(item) for item in signals]
            for ticker, signals in bundle.text_corpus_stream.items()
        },
        "ownership_overlays": {
            ticker: OwnershipRiskOverlay(**item)
            for ticker, item in bundle.ownership_overlays.items()
        },
        "regime_price_frame": frame_from_payload(bundle.regime_price_frame),
        "regime_vix_frame": frame_from_payload(bundle.regime_vix_frame),
        "regime_macro_frame": frame_from_payload(bundle.regime_macro_frame),
        "model_feature_frame": frame_from_payload(bundle.model_feature_frame),
        "precomputed_fundamental_outputs": [
            _fundamental_output_from_payload(item)
            for item in bundle.precomputed_fundamental_outputs
        ],
        "precomputed_sentiment_outputs": {
            ticker: SentimentAlphaFactor.model_validate(item)
            for ticker, item in bundle.precomputed_sentiment_outputs.items()
        },
        "precomputed_regime_output": (
            RegimeNodeOutput.model_validate(bundle.precomputed_regime_output)
            if bundle.precomputed_regime_output is not None
            else None
        ),
        "recommendation_evidence_context": dict(bundle.recommendation_evidence_context),
        "ingestion_status": dict(bundle.ingestion_status),
        "source_status": dict(bundle.source_status),
        "news_digest": dict(bundle.news_digest),
        "component_hashes": dict(bundle.component_hashes),
        "evidence_digests": dict(bundle.evidence_digests),
        "replay_published_labels": dict(bundle.published_labels),
        "replay_label_policy_reasons": dict(bundle.label_policy_reasons),
        "replay_explanations": dict(bundle.explanations),
        "expected_scoring_digest": manifest.expected_scoring_digest,
        "manifest_digest": manifest.bundle_digest,
        "replay_mode": True,
        "enable_combiner_llm_explanations": False,
        "enable_label_stability": False,
        "diagnostics": [
            f"replay:manifest={manifest.source_run_id}",
            f"replay:bundle_digest={manifest.bundle_digest}",
        ],
        "errors": {},
    }
    if isinstance(bundle, ScoringInputBundleV2):
        state["india_coverage"] = dict(bundle.india_coverage)
        state["price_frames"] = {
            ticker: frame
            for ticker, payload in bundle.price_frames.items()
            if (frame := frame_from_payload(payload)) is not None
        }
        state["benchmark_price_frame"] = frame_from_payload(bundle.benchmark_price_frame)
        state["company_profiles"] = dict(bundle.company_profiles)
        state["enable_capital_returns"] = bool(bundle.enable_capital_returns)
        state["enable_valuation"] = bool(bundle.enable_valuation)
        state["enable_phase8_analysis"] = bool(bundle.enable_phase8_analysis)
    return state
