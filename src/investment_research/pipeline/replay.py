"""Reconstruct a runnable graph state from a stored manifest.

Replay is the strictest path in the system: it must produce the recorded
scoring digest with **zero** provider calls, from nothing but the manifest.
That makes deserialisation a reproducibility contract rather than a
convenience, which is why it lives in its own module instead of beside the
builder — the builder may grow; this must not drift.

Direction of dependency is one-way: replay reads `manifest`, never the reverse.
"""

from __future__ import annotations

from dataclasses import fields
from typing import Any

import pandas as pd

from investment_research.contracts.evidence import IngestedSignal
from investment_research.contracts.fundamentals import (
    FundamentalAgentOutput,
    FundamentalSnapshot,
)
from investment_research.contracts.regime import RegimeNodeOutput
from investment_research.contracts.sentiment import SentimentAlphaFactor
from investment_research.analysis.ownership.signals import OwnershipRiskOverlay
from investment_research.pipeline.manifest import (
    RunManifestV1,
    RunManifestV2,
    ScoringInputBundleV2,
)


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
