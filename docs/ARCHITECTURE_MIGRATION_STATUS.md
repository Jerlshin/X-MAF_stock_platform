# Architecture Migration — Status

**Date:** 2026-08-17
**Plan:** `docs/ARCHITECTURE_RESTRUCTURE_MASTER_PLAN.md`
**Delivered architecture:** `docs/ARCHITECTURE.md`
**Baseline tag:** `pre-restructure` (commit `07997a9`)
**Branch:** `main`

Phases 0–6 of the plan's nine are complete. Phases 7–9 are not started, and
parts of 5 and 6 are deliberately incomplete. This document states exactly
what was done, what was not, and what the next session must know.

---

## 1. Test baseline

The plan could not execute the suite (no virtualenv in the checkout), so its
"709 passed" figure was a claim from 2026-08-13 rather than a measurement.
A virtualenv was created at `../venv` and a real baseline recorded.

| Measurement | Result |
|---|---|
| Baseline at `07997a9`, first run | 684 passed, 22 failed, 6 skipped |
| Baseline after installing `libomp` and `alpaca-py` | **693 passed, 13 failed, 6 skipped** |
| After Phases 0–6 | **717 passed, 13 failed, 7 skipped, 31 subtests passed** |

**All 13 failures are environmental and pre-existing.** None was introduced by
the migration; the same 13 fail at `pre-restructure`. They fall into three
groups:

| Failures | Cause |
|---|---|
| 10 in `test_live_model_feature_path.py` | `artifacts/models/**` contains only `.gitkeep`; the LambdaMART feature contracts are absent |
| 2 (`test_api_ui`, `test_india_pipeline_wiring`) | `runtime/cache/india_ingestion.sqlite` is empty, so sector and live-feature diagnostics are blank |
| 1 (`test_phase2_peer_semantics`) | `data/datasets/india/bhavcopy_stores/pit_membership.parquet` is absent |

The 9 failures fixed between the two baseline runs were `libomp` (XGBoost could
not load) and a missing `alpaca-py`. Installing the full extras set is worth
doing before the next session:

```bash
python3 -m venv ../venv
../venv/bin/python -m pip install -e ".[api,dev,sentiment-providers,screener-xlsx]"
brew install libomp     # XGBoost cannot load without it on macOS
```

The count rose from 693 to 717 because the migration added 24 tests
(architecture boundaries, import closure, import side effects, contract
versions). No test was deleted, weakened, or had an assertion changed.

---

## 2. A plan assumption that proved false

**The plan's Gate C is not achievable, and was not achievable before this work
started.**

Plan §14.4 designates the 7 committed manifests in `runtime/manifests/` as the
replay regression corpus, requiring each to "replay to its recorded
`expected_scoring_digest` with zero provider calls, after every phase."

Verified at `pre-restructure`, before any change:

- **6 of 7** (schema v1) load but fail the digest check. They record
  `combiner-v2` / `confidence-v1`; the code is at `combiner-v3` / `confidence-v2`.
  The scoring policy legitimately changed after those manifests were written, so
  the recorded digests describe a policy that no longer exists.
- **1 of 7** (schema v2, the CESC/COALINDIA/GAIL manifest) **cannot even be
  loaded**: `ScoringInputBundleV2` gained `price_frames`, `company_profiles`,
  `benchmark_price_frame`, and three `enable_*` fields without a schema-version
  bump, so the stored bundle digest can never re-validate.

`git log -S` places both changes in commit `07997a9` — the commit immediately
before this work — while the manifests were committed in `7e6f6bd`. The corpus
is stale by exactly one commit.

**Substitute gate used instead.** `tests/test_report_golden.py` already provides
what Gate C was meant to provide, and provides it by *value*:
`phase0_baseline.json` pins `fixture_scoring_digest`, the golden view is
compared byte-for-byte, and `test_manifest_replay_is_scoring_and_view_deterministic`
builds a manifest, replays it twice, and asserts digest equality. That test
passed at every commit in this migration, and
`tests/fixtures/golden_india_long_term_view.json` and `phase0_baseline.json` are
byte-identical to their state at `pre-restructure`.

**Action for the next session (not taken here — it is a product decision):**
either regenerate the manifest corpus under current policy versions, or accept
that replay compatibility is anchored by the golden fixture alone and delete
the stale manifests. Regenerating them requires populated data and is a
release-evidence decision, not a structural one.

---

## 3. Completed migrations

### Phase 0 — Baseline and hygiene (`99bf049`)

- Recorded a machine-readable import baseline (`scripts/architecture_baseline.py`,
  `docs/history/phase0_import_baseline.json`): 253 modules, 640 internal edges,
  60 deferred. Confirmed the plan's key numbers — `paths.py` has 37 importers
  and a 159-module closure.
- 11 dated `phase*.json` release records + the acceptance PDF moved from
  `tests/fixtures/` to `artifacts/release-evidence/2026-08-13/`. `.gitignore`
  gained `!artifacts/release-evidence/**` so this audit evidence stays versioned
  — without it the move would have silently untracked all 12 files.
- Operator CSVs moved from ephemeral `runtime/` to `operator-inputs/` with a
  provenance README; the space in `Par Yield.csv` removed.
- `egg-info` and `.DS_Store` untracked and ignored; `CLAUDE.md` tracked.
- README/`CLAUDE.md` TFT/GNN claim corrected — the files were 0 bytes.
- Point-in-time audits moved to `docs/history/`; inbound references updated.
- `docs/ARCHITECTURE.md` created.

### Phase 1 — Import discipline (`d41748d`)

The highest value-to-risk change in the plan, and it moved no module.

`__init__.py` no longer eagerly imports the pipeline. Because Python runs a
parent package's `__init__` before any submodule, that one line applied to every
import of every module in the tree.

| Module | Closure before | after |
|---|---:|---:|
| `paths` | 159 | 5 |
| `config.storage` | 159 | 9 |
| `data.store.engine` | 159 | 9 |
| `orchestration.reports.retail_view` | 162 | 15 |
| `data.news.cli` | 160 | 27 |
| `data.ingestion.india_pipeline` | 164 | 38 |

`configure_native_runtime()` still runs at package import before any scientific
library loads (invariant N5). The deprecated top-level re-exports still resolve,
via a PEP 562 `__getattr__`.

Enforcement added: `tests/architecture_rules.py` (layer map + AST import
extraction), `tests/test_architecture_boundaries.py` (recording mode),
`tests/test_import_closure.py`, `tests/test_no_import_side_effects.py`, and a
check-only ruff config.

### Phase 2 — `contracts/` (`1aa5212`)

Eight modules moved into `contracts/`, plus two extractions (`periods.py`,
`versions.py`) and `market.py`/`narration.py` added later. `contracts/evidence.py`
— the widest move at 35 references — was verified as byte-faithful by comparing
the module's AST hash before and after (`656c54d560707792` on both sides).

`contracts/versions.py` consolidates the 17 version constants governing
manifests, scoring policy, display-only analytics, and serialized views.
`tests/test_contract_versions.py` pins every value, making "a structural move
never bumps a version" executable.

Resolved forbidden dependency **R4** (`data/store` → `data/providers`).

### Phase 3 — `platform/` and `data/reference/` (`90f1930`)

`paths`/`environment`/`native_runtime` → `platform/`; `config/{storage,india_data}`
→ `platform/settings/`; new `platform/{time,settings/runtime}.py`.

`paths.py` resolves the worktree root by counting directories up from
`__file__`, so moving it one level deeper silently repointed the root.
Corrected to `parents[3]` and verified from an unrelated working directory.

`data/reference/` created, holding the nine universe/name constants extracted
from `live_runner`. Each was verified equal to its value at `HEAD` by evaluating
both definitions and comparing — this caught a real error: the first extraction
pass silently dropped `US_DOW_30_TICKERS`, `US_NASDAQ_100_TICKERS`, and
`INDIA_NIFTY_50_TICKERS`, which the test suite caught immediately.

All three inverted imports removed (**R2**, **R3**). The import-time dotenv
mutation removed (**D11**); the side-effect test is now enforced with no
exceptions.

### Phase 4 — `scoring/` and `analysis/` (`b653953`)

`scoring/` imports **only** `contracts/` and `platform/`, and that rule is
hard-enforced (`ENFORCED_LAYERS = {"scoring"}`). Three dependencies were
inverted to achieve it:

- `scoring/engine.py` constructed a concrete Ollama client. The protocol moved
  to `contracts/narration.py`; the engine takes an injected `client_factory`,
  supplied by `orchestration/nodes/combiner_node.py`. That node is the only
  production caller, so behaviour is unchanged.
- `confidence.py` / `label_policy.py` read version constants from
  `contracts/versions.py` instead of `orchestration/run_manifest.py`.
- `config/fundamental.py` was split by what each constant governs and **deleted
  outright** — no shim. All 11 consumers repointed.

`output/` dissolved (**R5**, **W6**, and the `output/` name collision **D21**).

`analysis/` created from `agents/`, `orchestration/regime/`, the sentiment
cascade, ownership signals, and the four reserved agent packages.

A genuine cycle was found and fixed: `analysis/ownership/signals.py` imported
`OwnershipStore` while `data/ownership/__init__.py` eagerly imported the signal
module. The store was only ever a typed parameter, so
`contracts/ownership.py` now declares `OwnershipEvidenceReader` — the
three-method read protocol the analysis actually needs.

### Phase 5 — Data plane, structural only (`656a293`)

`providers` → `acquisition`, `adapters` → `projection`, feeders → `acquisition/feeds`,
snapshot ladder → `snapshots/`, news → `evidence/`, screener import → `imports/`,
`market_screener` → `store/repositories/`, bhavcopy modules → `ingestion/bhavcopy/`.

Two classification calls worth re-reading: `download_india_nse_data` and
`build_india_price_store` are **runtime ingestion**, not offline tooling
(`india_pipeline` chains them into the canonical SQL import); and
`market_screener` was bypassing the repository layer it sat beside.

### Phase 6 — `research/`, partial (`65a146f`)

Training, panels, datasets, evaluation, diagnostics, and backtesting relocated
to `research/`.

Ten dead modules deleted, each verified to have **zero** importers across
`src/`, `tests/`, and `scripts/` first: the second LangGraph (`xmaf/state_machine/
{graph,state}.py`), the second CLI (`xmaf/main.py`), the second report generator,
the 0-byte computational engines, the superseded `parsers/` and `classifiers/`,
`orchestration/demo_runner.py`, and `config/xmaf/`.

`research/backtesting/` was **retained** despite having no runtime importer: it
is exercised by `tests/xmaf/test_agents.py` and designated by
`MVP_Full_Architecture_Plan.md` §7. Unused is not dead.

---

## 4. Incomplete migrations

### 4.1 Research isolation — the reason Phase 6 is partial

**16 runtime modules still import `research/`,** so the hard rule ("nothing
outside `research/` imports `research/`") is not enabled and the training stack
has not left the runtime import closure. Importing `live_runner` still loads 13
research modules.

They need three things, all of which are runtime concerns that happen to be
defined inside training scripts:

| Needed | Currently in | Belongs in |
|---|---|---|
| `DEFAULT_PRIMARY_ARTIFACT_DIR`, `DEFAULT_CHALLENGER_ARTIFACT_DIR`, `DEFAULT_OUTPUT_DIR` | `research/models/compare_lambdamart_final_models.py` | `platform/settings/` — they are paths |
| `build_ensemble_predictions` (30 lines) | same | `analysis/fundamental/` — inference |
| `_load_json`, `_validate_features`, `_score_frame` (20 lines) | `research/models/test_lambdamart_final_model.py` | `analysis/fundamental/` |
| `apply_cross_sectional_preprocessing` (25 lines) | `research/models/train_lambdamart_walk_forward.py` | `analysis/fundamental/` |
| `validate_artifact_ownership_promotion` (26 lines) | `research/panels/ownership_promotion.py` | `analysis/fundamental/model_safety` |

**Why it was not done here.** The functions are small, but they carry
transitive training helpers (`rank_normalize_by_query`, `zscore_by_query`,
`ENSEMBLE_METHOD_WEIGHTS`, `_transform_group`, `load_ownership_promotion_evidence`,
`OWNERSHIP_PROMOTION_FILENAME`, `OwnershipPromotionError`). Extracting them
correctly means moving that cluster too, and it sits directly on the model
inference path — the most sensitive code in the repository, and the area the
plan flags as highest-risk (H2/H3). It deserves its own session with the model
artifacts present so the scoring path can actually be exercised, which this
environment cannot do.

### 4.2 `datasetBuilder.py` — not split (plan H3)

4,321 lines, still at `data/fundamental/datasetBuilder.py`, still imported by
runtime code (`live_runner` twice deferred, `peer_universe`, both live feature
builders, `news/aliases`). It is mapped to the `research` layer by the boundary
test, so its runtime importers appear in the recorded violation inventory.

The plan's 8-way split (§12.5) is unchanged and still correct. `SECFundamentalLoader`
(1,167 lines) is the entire US fundamental provider and belongs in
`data/acquisition/us/`. Note that `tests/test_lambdamart_tools.py` patches
`datasetBuilder.yf` and reads `datasetBuilder.REGIME_FRED_SERIES`; both must
keep resolving through the split.

### 4.3 Phases 7–9 — not started

| Phase | Scope |
|---|---|
| 7 | `orchestration/` → `pipeline/`; `reports/` → `reporting/` + `analysis/{capital_returns,valuation,long_term}`; the `live_runner.py` 7-way split (H1); remove I/O from reporting (R6) |
| 8 | `interfaces/` — `cli.py`, `api.py`, and the 8 embedded CLIs |
| 9 | `data/datasets/` → `datasets/`; test-tree reorganisation; shim removal |

---

## 5. Compatibility shims

**78 modules** carry a `SHIM` marker. Each forwards attribute access to the
module that replaced it, rather than re-exporting by name, so a shim cannot
drift from what it fronts:

```python
_target = importlib.import_module("investment_research.<new path>")
def __getattr__(name): return getattr(_target, name)
```

They exist at every old path under `agents/`, `models/`, `data/fundamental/`,
`data/news/`, `data/providers/`, `orchestration/combiner/`,
`orchestration/regime/`, `xmaf/`, and the package root. Find them with:

```bash
grep -rln SHIM src/investment_research --include='*.py'
```

**Removal plan:** Phase 9, after Phases 7–8 repoint the remaining callers. They
are safe to hold — each is 3 lines of forwarding — but they are also why the
old import paths still appear in the boundary inventory.

Two shims predate this work and are unrelated to it:
`agents/fundamental/pipeline.py` and `orchestration/regime/macro_fetcher.py`,
both with test-only consumers.

---

## 6. Remaining architectural debt

Recorded violations: **84 → 71**. Deferred internal imports: **52 → 48**.
The live inventory is `tests/fixtures/architecture_baseline.json`.

| Debt | Status |
|---|---|
| D01 eager package `__init__` | **Cleared** (Phase 1) |
| D02 no boundary enforcement | **Cleared** (Phase 1) |
| D03 `live_runner` god-module | Open — Phase 7 |
| D04 three inverted imports | **Cleared** (Phase 3) |
| D05 `datasetBuilder` monolith | Open — §4.2 |
| D06 four canonical-store bypasses | Open — §7, needs sign-off |
| D07 four provider abstractions | Partially cleared — all now under `data/acquisition/`, but still three distinct protocols |
| D08 reporting performs I/O | Open — Phase 7 |
| D09 scoring imports an output formatter | **Cleared** (Phase 4) |
| D10 scattered schema types | **Cleared** (Phase 2) |
| D11 import-time env mutation | **Cleared** (Phase 3) |
| D12 scoring policy in `config/` | **Cleared** (Phase 4) |
| D13 vestigial `xmaf/` stack | **Cleared** (Phase 6) |
| D14 zero-byte "implemented" modules | **Cleared** (Phase 6) |
| D15 superseded `parsers/`/`classifiers/` | **Cleared** (Phase 6) |
| D16 36 `main()` / no CLI scaffolding | Open — Phase 8 |
| D17 `api.py` monolith | Open — Phase 8 |
| D18 two screener generations | Open — Phase 8, needs decision Q3 |
| D19 generated artifacts committed | **Cleared** (Phase 0) |
| D20 release evidence as fixtures | **Cleared** (Phase 0) |
| D21 root/package name collisions | Partially cleared — `output/` gone; `config/` and `data/` remain |
| D22 research code on runtime path | Partially cleared — relocated, not isolated (§4.1) |
| D23 duplicated helpers | Partially cleared — `utc_now`×3 collapsed; `_model_dump`×4, `_copy_errors`×5, `_json_default`×5 remain |
| D24 LangGraph required-but-optional | Open — Phase 7 |
| D25 no linter | **Cleared** (Phase 1, check-only) |
| D26 stale `egg-info` | **Cleared** (Phase 0) |
| D27 `CLAUDE.md` untracked | **Cleared** (Phase 0) |
| D28 docs assert a TFT/GNN engine | **Cleared** (Phase 0) |

---

## 7. Decisions deliberately NOT made

Each of these is listed in plan §20 as requiring human judgement. None was
made unilaterally.

| # | Decision | Why it was left |
|---|---|---|
| Q1 | Untrack `runtime/decision_history.sqlite` | Holds authoritative published-label hysteresis state. Untracking changes first-run published labels on a fresh clone — a product-visible effect. A copy was preserved outside the tree before any work began. |
| Q3 | Retire the legacy screener API | `/api/india/screener*` is the only generation the UI uses. Removing either is an external contract change. |
| Q4 | May a report run write ownership data? | Moving the call is structural; forbidding it is a cache-first **policy** change. |
| Q5 | Close gap-audit §4.2 item 1 (India live model features → `PriceRepository`) | Changes model inputs, hence learned scores, hence published scores. Requires parity-harness evidence and a walk-forward re-run. This is a data/model change wearing structural clothing. |
| Q6 | Fold `fundamental_agent_live.sqlite` into the canonical store | Touches the primary snapshot cache; affects US and India differently. |
| Q7 | `data/datasets/` → `datasets/` | Operators may hold symlinks or mounted volumes at the current path. |
| Q8 | Adopt a formatter | Would produce a whole-tree diff that drowns the migration. Linter enabled check-only instead. |

The four canonical-store bypasses (**D06**) remain open for the same reason:
three are behavioural policy (Q4) and the fourth changes published scores (Q5).

---

## 8. Verification performed

Run after every phase, and again at the end:

| Gate | Result |
|---|---|
| Full suite | 717 passed, 13 failed (environmental, unchanged), 7 skipped, 31 subtests |
| Golden view + `phase0_baseline.json` | **Byte-identical to `pre-restructure`** |
| Manifest replay determinism | `test_manifest_replay_is_scoring_and_view_deterministic` passing |
| Version constants | All 17 pinned and unchanged |
| Boundary test | Passing; `scoring/` hard-enforced |
| Import closure | `paths` ≤ 5, package root ≤ 5 and pandas-free |
| Import side effects | Enforced, zero exceptions |
| ruff | Clean |
| All 10 console scripts `--help` | Pass |
| `python -m investment_research --help` | Pass |
| `main.py` import + FastAPI app construction | Pass |
| `GET /`, `GET /api/tickers`, `GET /docs` | 200 / 200 / 200 |
| `alembic upgrade head` | No-op, no revision added |
| Duplicate module bodies | None |

Not verified, because the environment cannot: a warm-cache report run making
zero provider calls, PDF render inspection, and any model-scoring path
(no artifacts present).

---

## 9. Risks for the next session

1. **Do not treat the 13 failing tests as migration damage.** They fail
   identically at `pre-restructure`. Installing model artifacts and populating
   `runtime/cache/india_ingestion.sqlite` is the fix; changing the tests is not.
2. **The manifest corpus is stale (§2).** Decide whether to regenerate or
   retire it before relying on Gate C.
3. **`live_runner.py` (Phase 7 / H1) is the highest-risk remaining item.** It is
   the convergence point for CLI, API, and library, and owns the replay branch
   and manifest lifecycle. Split in reverse-risk order, one commit per
   extraction, with the golden test green after *each* — not just at the end.
4. **Research isolation (§4.1) touches model inference.** Do it with artifacts
   present so the scoring path can be exercised, and use the parity harness.
5. **Shim removal is Phase 9, not opportunistic.** Removing one early will break
   callers that Phases 7–8 have not yet repointed.
6. **Never regenerate `tests/fixtures/golden_india_long_term_view.json` or
   `phase0_baseline.json` to make a diff pass.** If either changes, the
   migration is wrong. That is the entire point of having them.

---

## 10. Rollback

- Tag `pre-restructure` marks the pre-migration state.
- One commit per phase; `git revert` of any single phase commit is clean.
- Every move used `git mv`, so `git log --follow` works across relocations.
- `runtime/decision_history.sqlite`, the 7 manifests, and `tests/fixtures/`
  were copied outside the working tree before any change.
