# Release validators

Acceptance runs that produce **release evidence**, not unit tests. They were in
`scripts/` and moved here because that is what they are: gates a release has to
pass, alongside the rest of the test tree rather than beside operator
diagnostics.

They are **not collected by the default suite**. `pyproject.toml` sets
`testpaths = ["tests"]`, but pytest only collects files matching `test_*.py`, and
every file here is named `validate_*` or `revalidate_*`. Running the suite does
not run them, which is deliberate: each takes minutes, several need populated
data, and their output is a dated artifact that must be written on purpose.

Run one explicitly:

```bash
../venv/bin/python tests/release/validate_phase8_release.py
../venv/bin/python tests/release/validate_phase3_scoring_policy.py
```

Their default output paths point at `artifacts/release-evidence/<date>/` and are
relative to the repository root, so invoke them from there.

| File | Gate |
|---|---|
| `validate_phase3_scoring_policy.py` | Supported-universe score and policy validation |
| `revalidate_phase3_period_semantics.py` | Fresh-backfill annual/interim semantics and score delta |
| `validate_phase4_operational_slo.py` | Cache/replay performance and zero-provider-call validation |
| `validate_phase8_launch_concurrency.py` | Initial launch concurrency contract |
| `validate_phase8_release.py` | Representative Phase 8 content and release acceptance |

The evidence they produce is versioned under `artifacts/release-evidence/`.
Regenerating a dated record replaces an audit result, so do it deliberately and
say so in the commit.
