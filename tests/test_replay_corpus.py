"""Replay-invariance gate over the seven committed run manifests.

**What this replaces.** The master plan's Gate C (§14.4) asked every committed
manifest to replay to its own recorded `expected_scoring_digest`. That gate was
already unachievable before the restructure began: six manifests were written
under `combiner-v2` / `confidence-v1` and the code is at `combiner-v3` /
`confidence-v2`, and the seventh cannot be loaded at all. Verified at tag
`pre-restructure`, so the corpus was stale by one commit, not broken by the
migration.

**What this asserts instead.** A manifest is a frozen set of scoring *inputs*.
Under a fixed policy it must always produce the same output — and a structural
change is never a policy change, so the value must not move. Every digest in
`tests/fixtures/replay_corpus_baseline.json` was measured by replaying the real
manifest at `pre-restructure`; this test replays the same file today and
demands the same value. That is the property the restructure can actually
break, and it is checked here by value against real recorded evidence rather
than against a synthetic fixture.

Replay is also required to be self-consistent (two replays agree) and free of
provider I/O — the manifest is the only input.

The corpus is deliberately *not* regenerated. Regenerating would discard the
only stored evidence of the pre-v3 policy era and would need populated data
this checkout does not have.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from investment_research.pipeline.graph import build_graph
from investment_research.pipeline.manifest import (
    canonical_scoring_payload,
    content_digest,
    load_manifest,
)
from investment_research.pipeline.replay import state_from_manifest
from investment_research.platform.paths import RUNTIME_MANIFEST_ROOT

BASELINE_PATH = Path(__file__).resolve().parent / "fixtures" / "replay_corpus_baseline.json"
_BASELINE = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
_MANIFESTS: dict[str, dict] = _BASELINE["manifests"]

_LOADABLE = sorted(name for name, entry in _MANIFESTS.items() if entry["loadable"])
_UNLOADABLE = sorted(name for name, entry in _MANIFESTS.items() if not entry["loadable"])


def _manifest_path(name: str) -> Path:
    return RUNTIME_MANIFEST_ROOT / f"{name}.manifest.json"


def test_corpus_is_present_and_complete() -> None:
    """All seven manifests exist. A missing one is a deleted regression input."""

    missing = [name for name in _MANIFESTS if not _manifest_path(name).exists()]
    assert not missing, f"replay corpus manifests are missing: {missing}"
    assert len(_MANIFESTS) == 7


@pytest.mark.parametrize("name", sorted(_MANIFESTS))
def test_manifest_files_are_unmodified(name: str) -> None:
    """The corpus is evidence. Editing a manifest invalidates every digest."""

    import hashlib

    actual = hashlib.sha256(_manifest_path(name).read_bytes()).hexdigest()
    assert actual == _MANIFESTS[name]["file_sha256"], (
        f"{name} was modified. The corpus is recorded evidence; it must not be "
        "edited or regenerated to make a test pass."
    )


@pytest.mark.parametrize("name", _LOADABLE)
def test_replay_digest_matches_the_pre_restructure_measurement(name: str) -> None:
    """Replaying a frozen bundle yields the value measured at `pre-restructure`.

    A structural move that changes this has changed scoring semantics, which is
    exactly what the restructure promised not to do.
    """

    entry = _MANIFESTS[name]
    manifest = load_manifest(_manifest_path(name))
    assert manifest.schema_version == entry["schema_version"]

    state = state_from_manifest(manifest, run_id=f"replay-corpus-{name}")
    digest = content_digest(canonical_scoring_payload(build_graph().invoke(state)))

    assert digest == entry["observed_replay_digest"], (
        f"{name} now replays to {digest}, but replayed to "
        f"{entry['observed_replay_digest']} at pre-restructure. Either a "
        "structural change altered scoring, or a scoring policy changed "
        "without a version bump. Do not update the baseline to match."
    )


@pytest.mark.parametrize("name", _LOADABLE[:2])
def test_replay_is_self_consistent(name: str) -> None:
    """Two replays of one manifest agree — no clock, randomness, or I/O leaks in."""

    manifest = load_manifest(_manifest_path(name))
    digests = {
        content_digest(
            canonical_scoring_payload(
                build_graph().invoke(state_from_manifest(manifest, run_id=f"pass-{index}"))
            )
        )
        for index in range(2)
    }
    assert len(digests) == 1, f"{name} replayed to {len(digests)} different digests"


@pytest.mark.parametrize("name", _LOADABLE)
def test_recorded_expected_digest_is_stale_as_documented(name: str) -> None:
    """Pin the *reason* Gate C cannot be met, so a future fix is visible.

    If someone regenerates the corpus under current policy, this test starts
    failing and forces the baseline — and the decision record — to be updated
    deliberately rather than silently.
    """

    entry = _MANIFESTS[name]
    manifest = load_manifest(_manifest_path(name))
    agrees = manifest.expected_scoring_digest == entry["observed_replay_digest"]
    assert agrees == entry["digests_agree"], (
        f"{name}: agreement between the manifest's recorded digest and the "
        "replayed digest changed. If the corpus was regenerated under the "
        "current policy, update tests/fixtures/replay_corpus_baseline.json and "
        "docs/ARCHITECTURE_MIGRATION_STATUS.md in the same commit."
    )


@pytest.mark.parametrize("name", _UNLOADABLE)
def test_unloadable_manifest_stays_recorded_with_its_cause(name: str) -> None:
    """Any manifest recorded as unloadable must still fail, and must say why.

    The corpus currently has none: the one entry that was unloadable — the v2.0
    bundle — was repaired in the 2026-08-17 audit. This test is kept because a
    future in-place schema change can reintroduce the condition, and a manifest
    that starts failing to load must be a recorded decision rather than a
    silent loss.
    """

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        load_manifest(_manifest_path(name))


@pytest.mark.parametrize("name", sorted(_MANIFESTS))
def test_bundle_digest_verifies_against_the_bundle_as_stored(name: str) -> None:
    """`bundle_digest` describes the bytes on disk, not a reparse of them.

    This is the invariant the v2.0 manifest violated for as long as the digest
    was re-derived from the parsed model: pydantic filled the six fields the
    schema gained after that manifest was written, those defaults entered the
    dump, and the recorded digest could never match again. Hashing the stored
    payload is both the repair and the stronger check — it verifies what a
    reader actually loaded rather than a reconstruction of it. Asserted for all
    seven so a future in-place schema extension cannot lock another manifest
    out unnoticed.
    """

    payload = json.loads(_manifest_path(name).read_text(encoding="utf-8"))
    assert content_digest(payload["bundle"]) == payload["bundle_digest"]
    load_manifest(_manifest_path(name))  # must not raise
