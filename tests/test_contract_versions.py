"""Pin every published version constant to its released value.

A structural change must never bump one of these: doing so would falsely signal
a policy change and invalidate the promotion and replay evidence recorded
against the old value. A *semantic* change must bump one — and then this test
fails, which is the intended prompt to update the expected value here together
with regenerated evidence.

This is the executable form of the "version bumps" rule in docs/ARCHITECTURE.md
and of plan invariant I23.
"""

from __future__ import annotations

from investment_research.contracts import versions

# The released values as of the architecture restructure. Changing a value here
# without regenerating promotion/replay evidence is the failure mode this test
# exists to prevent.
EXPECTED: dict[str, str] = {
    "MANIFEST_SCHEMA_VERSION": "1.0",
    "SCORING_INPUT_SCHEMA_VERSION": "1.0",
    "MANIFEST_SCHEMA_VERSION_V2": "2.0",
    "SCORING_INPUT_SCHEMA_VERSION_V2": "2.0",
    "SCORE_POLICY_VERSION": "combiner-v3",
    "FUNDAMENTAL_SCORE_POLICY_VERSION": "fundamental-rank-v3",
    "CONFIDENCE_POLICY_VERSION": "confidence-v2",
    "LABEL_POLICY_VERSION": "label-stability-v1",
    "CAPITAL_RETURNS_POLICY_VERSION": "capital-returns-v1",
    "WACC_POLICY_VERSION": "india-sector-wacc-range-v1-2026",
    "VALUATION_POLICY_VERSION": "valuation-v1",
    "LONG_TERM_ANALYSIS_POLICY_VERSION": "long-term-analysis-v1",
    "REPORT_VIEW_VERSION": "retail-view-v3",
    "CAPITAL_RETURNS_REPORT_VIEW_VERSION": "retail-view-v4",
    "VALUATION_REPORT_VIEW_VERSION": "retail-view-v5",
    "LONG_TERM_REPORT_VIEW_VERSION": "retail-view-v6",
    "RUN_METRICS_VERSION": "run-metrics-v1",
}


def test_every_version_constant_matches_its_released_value() -> None:
    actual = {name: getattr(versions, name) for name in EXPECTED}
    assert actual == EXPECTED


def test_versions_module_exports_exactly_the_pinned_set() -> None:
    """A new published version must be pinned here, not added silently."""

    assert set(versions.__all__) == set(EXPECTED)


def test_modules_that_re_export_versions_agree_with_the_source() -> None:
    """Re-export sites must not shadow the canonical value with a literal."""

    from investment_research.contracts import reporting
    from investment_research.pipeline import manifest as run_manifest, metrics

    assert run_manifest.SCORE_POLICY_VERSION == versions.SCORE_POLICY_VERSION
    assert run_manifest.CONFIDENCE_POLICY_VERSION == versions.CONFIDENCE_POLICY_VERSION
    assert run_manifest.LABEL_POLICY_VERSION == versions.LABEL_POLICY_VERSION
    assert (
        run_manifest.FUNDAMENTAL_SCORE_POLICY_VERSION
        == versions.FUNDAMENTAL_SCORE_POLICY_VERSION
    )
    assert run_manifest.MANIFEST_SCHEMA_VERSION == versions.MANIFEST_SCHEMA_VERSION
    assert metrics.RUN_METRICS_VERSION == versions.RUN_METRICS_VERSION
    assert reporting.REPORT_VIEW_VERSION == versions.REPORT_VIEW_VERSION
    assert (
        reporting.LONG_TERM_REPORT_VIEW_VERSION
        == versions.LONG_TERM_REPORT_VIEW_VERSION
    )
