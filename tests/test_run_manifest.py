import json
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from investment_research.data.fundamental.schemas import (
    FundamentalAgentOutput,
    FundamentalSnapshot,
)
from investment_research.orchestration.graph import build_graph
from investment_research.orchestration.live_runner import run_live_pipeline
from investment_research.orchestration.regime.schemas import RegimeNodeOutput
from investment_research.orchestration.run_manifest import (
    RunManifestV1,
    ScoringInputBundleV1,
    build_manifest,
    canonical_scoring_payload,
    content_digest,
    load_manifest,
    save_manifest,
)


def snapshot() -> FundamentalSnapshot:
    return FundamentalSnapshot(
        ticker="AAA",
        market="US",
        currency="USD",
        sector="Technology",
        industry="Software",
        as_of_date="2026-07-24",
        fiscal_period_end="2025-12-31",
        raw_statements={},
        derived_metrics={},
        missing_fields=[],
        eligibility_status="ELIGIBLE",
        eligibility_reasons=[],
        source_freshness={"annual_statement_age_days": 100},
        data_quality_score=90.0,
    )


def output() -> FundamentalAgentOutput:
    return FundamentalAgentOutput(
        ticker="AAA",
        market="US",
        currency="USD",
        as_of_date="2026-07-24",
        fiscal_period_end="2025-12-31",
        eligibility_status="ELIGIBLE",
        data_quality_score=90.0,
        timestamp="2026-07-24T00:00:00Z",
        alpha_score=60.0,
        raw_quality_score=7.0,
        raw_growth_score=6.0,
        raw_safety_score=7.0,
        raw_valuation_score=5.0,
        top_drivers=[("Quality", 12.0)],
        red_flags=[],
        key_metrics={},
        confidence="high",
        peer_group_type="sector",
        peer_group_label="Technology",
        peer_count=8,
        annual_statement_age_days=100,
    )


def regime() -> RegimeNodeOutput:
    return RegimeNodeOutput(
        equity_trend_regime="BULL",
        volatility_regime="NORMAL_VOL",
        rate_regime="NEUTRAL",
        macro_growth_regime="EXPANSION",
        overall_regime="RISK_ON",
        subregime_coverage=1.0,
        drivers=[],
        features_used={},
        diagnostics=[],
    )


class RunManifestTests(unittest.TestCase):
    def _completed_state(self):
        return build_graph().invoke(
            {
                "run_id": "fixture-run",
                "as_of_date": "2026-07-24",
                "horizon": "long_term",
                "market": "US",
                "tickers": ["AAA"],
                "fundamental_snapshots": [snapshot()],
                "fundamental_peer_snapshots": [],
                "text_corpus_stream": {"AAA": []},
                "ownership_overlays": {},
                "sentiment_lookback_days": 7,
                "precomputed_fundamental_outputs": [output()],
                "precomputed_sentiment_outputs": {},
                "precomputed_regime_output": regime(),
                "recommendation_evidence_context": {
                    "model_available": False,
                    "model_status": "unavailable",
                },
                "replay_mode": True,
                "enable_label_stability": False,
                "enable_combiner_llm_explanations": False,
                "diagnostics": [],
                "errors": {},
            }
        )

    def test_manifest_round_trip_and_zero_loader_replay(self):
        completed = self._completed_state()
        manifest = build_manifest(completed, source_status={"market": "US"})

        with tempfile.TemporaryDirectory() as tmpdir:
            path = save_manifest(manifest, Path(tmpdir) / "fixture.manifest.json")
            loaded = load_manifest(path)
            replayed = run_live_pipeline(
                [],
                replay_manifest=path,
                save_report=False,
                save_manifest_snapshot=False,
            )

        self.assertEqual(loaded.bundle_digest, manifest.bundle_digest)
        self.assertEqual(
            content_digest(canonical_scoring_payload(replayed.final_state)),
            manifest.expected_scoring_digest,
        )
        self.assertTrue(replayed.final_state["replay_mode"])
        self.assertTrue(
            any("replayed" in item for item in replayed.final_state["diagnostics"])
        )

    def test_tampered_bundle_is_rejected(self):
        completed = self._completed_state()
        manifest = build_manifest(completed, source_status={"market": "US"})
        payload = manifest.model_dump(mode="json")
        payload["bundle"]["tickers"] = ["TAMPERED"]
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "tampered.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValidationError):
                load_manifest(path)

    def test_v1_manifest_remains_readable_after_v2_upgrade(self):
        bundle = ScoringInputBundleV1(
            as_of_date="2026-07-24", market="US", horizon="long_term",
            tickers=["AAA"], sentiment_lookback_days=7,
        )
        manifest = RunManifestV1(
            source_run_id="legacy-run",
            bundle_digest=content_digest(bundle.model_dump(mode="json")),
            expected_scoring_digest="legacy-scoring-digest",
            bundle=bundle,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            loaded = load_manifest(save_manifest(manifest, Path(tmpdir) / "legacy.json"))
        self.assertIsInstance(loaded, RunManifestV1)
        self.assertEqual(loaded.bundle.schema_version, "1.0")

    def test_v2_manifest_carries_india_coverage(self):
        completed = self._completed_state()
        coverage = {"complete": False, "provider_calls": 0, "skipped_reason": "fixture"}
        manifest = build_manifest(completed, source_status={"market": "INDIA", "india_ingestion": coverage})
        self.assertEqual(manifest.schema_version, "2.0")
        self.assertEqual(manifest.bundle.india_coverage, coverage)


if __name__ == "__main__":
    unittest.main()
