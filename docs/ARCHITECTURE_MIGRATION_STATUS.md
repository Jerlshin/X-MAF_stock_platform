# Architecture Migration — Status

**Date:** 2026-08-17
**Plan:** `docs/ARCHITECTURE_RESTRUCTURE_MASTER_PLAN.md`
**Delivered architecture:** `docs/ARCHITECTURE.md`
**Baseline tag:** `pre-restructure` (commit `07997a9`)
**Branch:** `main`

**All nine phases of the plan are complete.** Session 1 delivered Phases 0–6
(partially); session 2 delivered Phases 7–9, completed the research isolation
that Phase 6 left open, and resolved the manifest-corpus question.

**Session 3 took the consolidation pass this document deferred.** Its record is
`docs/ARCHITECTURE_CONSOLIDATION_REPORT.md`: violations 53 → 32 with a written
reason now required for each survivor, eleven duplicated definitions collapsed,
three enforcement mechanisms repaired after being found vacuous, and 46 broken
path references removed from the README. §7 below is superseded by that report;
everything else here still stands, and none of the six escalated decisions in §6
has moved.

What remains is not relocation. It is the dependency cleanup that could not be
verified without a model environment, plus five decisions that are not the
architect's to make. Both are enumerated below with evidence.

---

## 1. Test baseline

| Measurement | Result |
|---|---|
| Baseline at `07997a9` | 684 passed, 22 failed, 6 skipped |
| After installing `libomp` and `alpaca-py` | **693 passed, 13 failed, 6 skipped** |
| After Phases 0–6 (session 1) | 717 passed, 13 failed, 7 skipped, 31 subtests |
| **After Phases 7–9 (session 2)** | **815 passed, 13 failed, 7 skipped, 31 subtests** |

**The same 13 failures fail at `pre-restructure`.** They are environmental, and
each has a named missing input rather than a suspected one:

| Failures | Missing input |
|---|---|
| 10 in `test_live_model_feature_path.py` | `artifacts/models/**` contains only `.gitkeep`; the LambdaMART feature contracts and bundles are absent |
| 2 (`test_api_ui`, `test_india_pipeline_wiring`) | `runtime/cache/india_ingestion.sqlite` has schema but no sector or symbol rows |
| 1 (`test_phase2_peer_semantics`) | `data/datasets/india/bhavcopy_stores/pit_membership.parquet` is absent |

The count rose from 717 to 815 because 98 tests were added and none was deleted,
weakened, or had an assertion relaxed. New coverage:

| Test module | Asserts |
|---|---|
| `test_replay_corpus.py` | The 7 committed manifests replay to their measured digests (§2) |
| `test_pipeline_public_surface.py` | `run_live_pipeline`'s signature by parameter; every split name still exists at one home; the pre-migration paths are gone |
| `test_http_surface.py` | 12 routes, 15 request fields, rate-limit constants, 4 error paths |
| `test_console_scripts.py` | 11 script targets resolve; the report CLI's 26 flags |
| `test_graph_backend_equivalence.py` | LangGraph and the fallback execute the same node order |
| `test_import_closure.py` (extended) | No runtime entry point loads `research/` or the dataset builder |

To reproduce:

```bash
python3 -m venv ../venv
../venv/bin/python -m pip install -e ".[api,dev,sentiment-providers,screener-xlsx]"
brew install libomp     # XGBoost cannot load without it on macOS
PYTHONDONTWRITEBYTECODE=1 ../venv/bin/python -m pytest tests -q
```

---

## 2. The manifest corpus — resolved

**Plan Gate C is not achievable, and never was.** Plan §14.4 required each of
the 7 committed manifests in `runtime/manifests/` to replay to its own recorded
`expected_scoring_digest`.

Verified independently this session by replaying every manifest in a worktree
at tag `pre-restructure`:

- **6 of 7** load but produce a digest different from the one they record. They
  were written under `combiner-v2` / `confidence-v1`; the code is at
  `combiner-v3` / `confidence-v2`. A policy change is *supposed* to change the
  digest.
- **1 of 7** (the 2026-08-12 CESC/COALINDIA/GAIL manifest, schema v2) cannot be
  loaded at all. `ScoringInputBundleV2` gained `price_frames`,
  `benchmark_price_frame`, `company_profiles`, and three `enable_*` fields in
  commit `07997a9` **without a schema-version bump**, so the stored
  `bundle_digest` — computed over the narrower field set — can never
  re-validate.

Both results are byte-identical at `pre-restructure` and at `HEAD`. The corpus
was stale by exactly one commit before this work began.

### The decision

Of the four options considered — regenerate, retire, establish a new corpus, or
fall back to the golden fixture — none was taken as stated. The corpus is
**reclassified**, which preserves what Gate C was for:

- **Not regenerated.** Regenerating needs populated data this checkout does not
  have, and would destroy the only stored evidence of the pre-v3 policy era.
- **Not deleted.** These are the only real-data replay inputs in the
  repository, and plan N4 forbids it.
- **Reclassified** from "digest-authoritative release corpus" to **replay-
  invariance corpus**. A manifest is a frozen set of scoring *inputs*; under a
  fixed policy it must always produce the same output, and a structural change
  is never a policy change. `tests/fixtures/replay_corpus_baseline.json` pins
  the digest each one produces. Those values were **measured**, not invented:
  each came from replaying the real manifest at `pre-restructure`, and the file
  records the commit it was measured at.

`tests/test_replay_corpus.py` (23 tests) enforces it: each manifest is hashed
so the corpus cannot be quietly edited, each replays to its measured digest,
replay is self-consistent across two passes, the *staleness itself* is asserted
so a future regeneration must update the record deliberately, and the v2 load
failure is asserted rather than skipped so the defect stays visible.

This gate was green after every extraction in the `live_runner` split.

### Escalated, not fixed

The v2 schema defect is a real bug with a known fix — freeze a
`ScoringInputBundleV2_0` at the original field set and bump what new runs emit
to 2.1. It was **not** done here: it changes the manifest schema version
recorded in release evidence, which is a product decision, not a structural
one.

---

## 3. What each phase delivered

Session 1 (Phases 0–6) is described in the git history: `99bf049` baseline and
hygiene, `d41748d` import discipline, `1aa5212` `contracts/`, `90f1930`
`platform/` and `data/reference/`, `b653953` `scoring/` and `analysis/`,
`656a293` the data plane, `65a146f` `research/`.

### Phase 7 — `pipeline/` and `reporting/`

Four commits.

**`60245c4`** moved the graph, state, node wrappers, and metrics into
`pipeline/`. `_copy_errors` had five byte-identical private copies; it is now
`pipeline/nodes/node_base.py::copy_errors`, where the per-ticker error
carry-forward contract belongs.

**`dc19ca9`** split `run_manifest.py` into `pipeline/manifest.py` (bundle
schemas, canonical digest, build/save/load) and `pipeline/replay.py`
(reconstruction). They have different obligations: the builder may grow as the
state grows, the reconstructor must not drift. Every definition that stayed was
asserted byte-identical to its pre-split source segment by AST comparison.

**`d950c59` + `1334302`** are the `live_runner` split (plan H1), taken in
reverse-risk order with the full suite and the replay corpus green in between:

| Extracted | To |
|---|---|
| Market alias normalisation, ticker parsing | `contracts/market.py` |
| Symbol churn rules | `data/reference/ticker_maintenance.py` |
| The 10 catalog functions | `data/reference/ticker_catalog.py` |
| Report/PDF/run-id writing | `pipeline/assembly/artifacts.py` |
| Ownership overlay (read) | `pipeline/assembly/ownership.py` |
| Ownership refresh (write) | `data/ingestion/ownership_refresh.py` |
| Panel resolution + safety gate | `pipeline/assembly/model_features.py` |
| Snapshots, regime data, India preflight | `pipeline/assembly/inputs.py` |
| `run_live_pipeline` and the two paths | `pipeline/runner.py` |
| The as-of boundary helper | `platform/time.py::known_by_datetime` |

Each extraction was verified byte-identical by AST source-segment comparison;
the only differences are four helper renames. `RunRequest` replaces the 31
threaded keyword arguments and `ResolvedRun` holds the normalised market,
parsed tickers, decision date, and the single authoritative answer to "may this
run refresh" — previously recomputed at eight call sites. `run_live_pipeline`
keeps its exact public signature, asserted parameter-by-parameter.

**`033682c`** split `orchestration/reports/` into `reporting/` and `analysis/`,
and closed **R6**:

- `pdf_primitives` no longer constructs a `MarketDataService` when no price
  fetcher is injected. A renderer that opens a network connection mid-report is
  not a function of the state it was handed, and on the replay path any live
  read invalidates the reproduction.
- `news_digest` no longer opens the news store; opening moved to
  `pipeline/assembly/evidence.py::open_news_store`.
- `report_evidence` was pure loading, so all of it moved to assembly.
- `reporting/` is now in `IO_FREE_LAYERS`, so this cannot regress.

The three display-only engines moved to `analysis/` (plan H4). Their guarantee
is strictly stronger after the move: `scoring/` is hard-enforced to import only
`contracts/` and `platform/`, so the code that computes a published score now
*structurally cannot* reach them.

LangGraph became an optional extra (**D24**), with a test that invokes both
backends over a recording state and asserts an identical node order.

### Phase 8 — `interfaces/` (`1edf267`)

`api.py` became an app plus four routers grouped by resource, with the request
schemas, the spawned worker, and the rate limiter in their own modules. **The
OpenAPI paths and component schemas are byte-identical to the pre-split
capture.**

Ten CLI entry points were collected under `interfaces/cli/`. Six modules moved
whole; three — `india_data`, `ops`, `model_audit` — were `main()` functions
living at the bottom of large ingestion and audit modules, so importing the
ingestion pipeline also defined a CLI. All 26 report-CLI flags are byte-identical
to their pre-move spelling, verified by diff against the previous commit.

`investment-research-regime` is registered for the first time; it had a `main()`
reachable only by module path.

**A plan contradiction was resolved on evidence.** Plan §11 places
`interfaces/cli/panels.py ← prepare_phase_panel, ownership_promotion`, which
contradicts its own §10.2 allow-list (interfaces may not import research) and
would put the training stack back on the delivery layer's import path. The
research CLIs are registered as console scripts pointing at `research/`
directly. A console script is packaging metadata, not an import edge, so the
script names are preserved at no cost to the runtime closure.

### Research isolation (`5024525`, `5defe8d`)

This is what Phase 6 left open, and it was the largest remaining item.

Sixteen edges from ten modules put the training stack on the scoring path,
because small runtime concerns happened to be *defined* inside training
scripts. Each was classified before it was moved, and only the inference or
shared half went down:

| Moved | To | Why it is not training |
|---|---|---|
| Artifact directories | `platform/settings/model_artifacts.py` | Deployment topology, like the database paths beside them |
| Ensemble blending | `analysis/fundamental/ensemble.py` | Fixed-weight blend run at scoring time and at offline validation |
| Model load, feature validation, prediction, cross-sectional transform | `analysis/fundamental/inference.py` | The transform must be identical at training and inference |
| Promotion-evidence *verification* | `analysis/fundamental/artifact_promotion.py` | Fires every time a model is loaded; a gate that lives only in the training package is decorative |
| Price-feature engine | `analysis/fundamental/price_features.py` | Historical builders and live scoring must compute momentum, volatility, and drawdown identically |

`datasetBuilder.py` then gave up six clusters leaf-first: the ticker universes
and CIK fallbacks to `data/reference/`, the sector-ETF and FRED maps to
`data/reference/benchmarks.py`, sector-relative ranking and alpha factors to
`analysis/fundamental/`, the eight regime columns (network I/O) to
`data/acquisition/us/regime_features.py`, and the NSE constituent fetch to
`data/acquisition/india/universe_metadata.py`. It moved to
`research/datasets/builder.py` and is 4,321 → 3,723 lines.

**Research imports all of it back rather than keeping copies.** That direction
is the point: a cross-sectional transform or a price-feature window that
differed between training and inference would silently corrupt every score, and
no test that only trains would notice.

Enforcement is both static and by execution:

- `test_architecture_boundaries.py` has the research rule with a one-entry
  allow-list — the bhavcopy download tool's `--prepare-stores` chaining, which
  must stay *deferred* (asserted), and which the runtime India pipeline never
  triggers (`india_pipeline.py` sets `prepare_stores = False`). A second test
  fails if an allow-list entry goes stale.
- `test_import_closure.py` imports `pipeline.runner`, the report CLI, the HTTP
  app, and the India ingestion pipeline in fresh subprocesses and asserts
  `sys.modules` contains **zero** research modules and no dataset builder.
  Static analysis can be satisfied by a deferred import that still runs on
  every call; this measures what is actually loaded.

**Measured: `pipeline.runner`'s closure is 174 internal modules, 0 from
research.**

### Phase 9 — consolidation (`2c320f6`)

110 forwarding shims existed; exactly one was still referenced from outside
itself. The 109 unreferenced ones are deleted, each verified free by searching
`src/`, `tests/`, `scripts/`, `main.py`, `pyproject.toml`, and `alembic.ini`
first. Nine packages then held nothing but a re-exporting `__init__` and are
gone: `agents/`, `config/`, `models/`, `xmaf/`, `orchestration/`, `data/news/`,
`data/screener_import/`, `data/providers/`, `data/fundamental/`. The four
reserved analysis packages stay — they are documented roadmap markers (N17).

`investment_research.api` is **kept and reclassified from shim to stable
alias**: `uvicorn investment_research.api:app` is documented and is not among
the breaking changes plan §14.6 permits.

The §14.6 breaking changes landed in the docs in the same commit, as that
section requires: the README and the India runbook now name console scripts
instead of `python -m investment_research.data.…`, which no longer have a
`main()`.

`tests/architecture_rules.py` dropped 61 dead layer prefixes; keeping them would
let a module reappear at a pre-migration path and still be classified.

---

## 4. Stale string patches found and fixed (plan H6)

Plan H6 warns that a stale `patch("...")` target silently patches nothing while
the test keeps passing. Seven were exposed by these moves. **Every one failed
loudly rather than silently**, because the moves relocated the *resolving*
module rather than leaving a same-named attribute behind:

| Test | Was patching | Now patches |
|---|---|---|
| `test_live_orchestrator_runner` | `live_runner.prepare_india_coverage` | `pipeline.runner.prepare_india_coverage` |
| `test_live_orchestrator_runner` | `live_runner.load_fundamental_snapshots` | `pipeline.runner.load_fundamental_snapshots` |
| `test_live_model_feature_path` | `live_runner.default_model_feature_panel_for_market` | `pipeline.assembly.model_features.…` |
| `test_live_model_feature_path` | `live_runner.build_live_india_model_frame` | `pipeline.assembly.model_features.…` |
| `test_india_regime_data` | `live_runner.MarketDataService` | `pipeline.assembly.inputs.MarketDataService` |
| `test_india_screener_api` | `api.get_engine` | `interfaces.http.routers.screener.get_engine` |
| `test_lambdamart_tools` ×2 | `datasetBuilder._download_close_prices` / `_download_fred_series` | `data.acquisition.us.regime_features.…` |

For the two model-feature targets, rebinding was verified directly: patching
the new target rebinds the object the code calls, and patching the old one
would have left it untouched.

---

## 5. Decisions made this session

Each was decided from repository evidence, and each is reversible.

### D-1 · Manifest corpus reclassified, not regenerated

See §2. Evidence: replay at `pre-restructure` produces byte-identical results to
replay at `HEAD`, so the staleness pre-dates the migration. Consequence: Gate C
as written can never pass; the property it defended is now checked by value
against measured evidence.

### D-2 · `runtime/decision_history.sqlite` stays tracked (plan Q1 / H9)

**Evidence.** Tracked, 61 KB, 11 rows in `label_state` and 18 in
`label_observations`, holding `current_label`, `pending_label`, `pending_count`,
and `last_evidence_digest` per (ticker, horizon, policy_version) under
`label-stability-v1`.

**Decision: keep it tracked.** This file is the reason the `published_labels`
recorded in the committed manifests are reproducible. Untracking it means a
fresh clone starts `label-stability-v1` cold, so the first run publishes the raw
label with no hysteresis while a developer with history publishes a possibly
different one — for identical inputs. That is a reproducibility loss taken for
tidiness, which is exactly the trade this migration must not make.

The plan's recommended option (b) — untrack and ship a seeded baseline under
`artifacts/` — is equivalent in effect to keeping it tracked but strictly worse:
it creates a second copy that can drift from the one runs actually write to.

**Honest cost:** a live run mutates the file, so it shows as dirty in
`git status`. That is the accepted price.

**Adjacent decision taken:** `runtime/checkpoints/india_data_*.json` **is** now
untracked and git-ignored. It is resumable ingestion state — regenerable,
machine-specific, read by no test, and affecting no published output. It is the
part of plan §12.12 that carries no reproducibility cost.

### D-3 · Both screener API generations retained (plan Q3)

**Evidence.** `ui/screener.js` calls only `/api/india/screener`,
`/api/india/screener/meta`, and `/api/india/stocks/{symbol}/history`. The
`/api/screener*` generation — the newer, materialized, freshness-aware,
rate-limited one — has **no client in this repository**.

**Decision: keep both, and make the duplication visible.** Both now live in one
router module with the split documented at the top. Removing `/api/screener*`
deletes a documented endpoint that a client outside this repository may use;
migrating the UI to it is a UI change, and N20 requires zero UI change. Neither
belongs in a structural migration. The retire-or-migrate choice is escalated.

### D-4 · Ownership refresh moved, its permission unchanged (plan Q4 / H8)

`refresh_india_ownership_data` now lives in `data/ingestion/ownership_refresh.py`
— the correct side of the boundary, since it opens a network connection and
writes records. **The call site in `pipeline/runner.py` is unchanged**: same
point, same runs, same conditions.

Moving the function is structural. Forbidding a report run to write at all is a
cache-first *policy* change with operational consequences for anyone relying on
a report run to freshen ownership data. That half is escalated. It is now a
one-line change — deleting one call — rather than an untangling.

### D-5 · `data/datasets/` not renamed to `datasets/` (plan Q7 / H10)

**Evidence.** `data/datasets/**` is git-ignored except `.gitkeep` and a README,
so the tracked tree gains nothing from the move. Operators may hold symlinks or
mounted volumes at the current path, and moving it silently orphans their data.
`paths.py` derives every dataset root from one `DATASETS_ROOT` constant, so the
move stays a one-line change whenever it is wanted.

**Decision: decline.** The only benefit is removing a name collision with the
`data/` source package; the cost is a silent operational break. The plan itself
rates it "low value, non-zero operational cost."

### D-6 · Research CLIs are not routed through `interfaces/`

See Phase 8 above. The plan's §11 tree contradicts its own §10.2 allow-list;
§10.2 wins, because routing them through `interfaces/` would undo the isolation
Phase 6 exists to create.

---

## 6. Decisions deliberately escalated

None was made unilaterally. Each needs a product or operational owner.

| # | Decision | Why it is not the architect's call | Recommendation |
|---|---|---|---|
| **E1** | Repair the v2 manifest schema defect (§2) | Changes the schema version new runs emit, which is recorded in release evidence | Freeze `ScoringInputBundleV2_0` at the original field set, emit 2.1 going forward, regenerate the corpus once data is available |
| **E2** | May a report run write ownership data? (Q4) | Cache-first policy with operational consequences | Move refresh to scheduled jobs only; the code is now positioned for it |
| **E3** | Retire or migrate a screener API generation (Q3) | External contract + a UI change | Migrate the UI to `/api/screener*` and deprecate the India-prefixed one, in a functional change |
| **E4** | Close gap-audit §4.2 item 1 — India live model features → `PriceRepository` (Q5) | **Changes model inputs, hence learned scores, hence published scores** | Treat as a data/model change: parity harness (`research/panels/parity_harness.py`) plus a walk-forward re-run, never as a restructure item |
| **E5** | Fold `fundamental_agent_live.sqlite` into the canonical store (Q6) | Touches the primary snapshot cache; affects US and India differently | Defer. §9.3 records the trigger: India projection covering 100% of snapshot fields *and* a store-backed US snapshot path. Neither holds. |
| **E6** | Adopt a formatter (Q8) | Whole-tree diff | After this migration is reviewed, not during |

---

## 7. Remaining architectural debt

Recorded violations: **84 → 53**. Deferred internal imports: **52 → 46**.
Shims: **110 → 0**. The live inventory is `tests/fixtures/architecture_baseline.json`.

The remaining 53 are concentrated, and none is a misplaced module:

| Edge class | Count | What closing it requires |
|---|---:|---|
| `analysis/ → data/*` | 23 | Injected readers instead of direct store access in the analytical engines |
| `data/*` cross-imports | 16 | Repository-layer consolidation (the four open bypasses live here) |
| `reporting/ → analysis/` | 3 | Moving the display-only computation into the report node |
| `reporting/ → scoring/` | 2 | A label vocabulary the renderer can read without importing the scorer |
| `interfaces/ → analysis/` | 2 | The regime CLI and the panel-audit CLI |
| everything else | 7 | — |

**This was the consolidation pass, and session 3 took it.** The counts above are
the pre-consolidation state; see `docs/ARCHITECTURE_CONSOLIDATION_REPORT.md` for
what closed, what did not, and why. Fifteen of these edges turned out to be a
shared vocabulary filed under the wrong owner rather than a mechanism problem,
and moving the definition closed them without changing any mechanism. The
`analysis/ → data/acquisition` group is the genuine mechanism change and remains
open, because it alters a public default on a model path this environment cannot
execute.

| Debt | Status |
|---|---|
| D01 eager package `__init__` | **Cleared** |
| D02 no boundary enforcement | **Cleared** |
| D03 `live_runner` god-module | **Cleared** — Phase 7 |
| D04 three inverted imports | **Cleared** |
| D05 `datasetBuilder` monolith | **Cleared for the runtime**; still 3,723 lines, but off every runtime closure |
| D06 four canonical-store bypasses | Open — E2/E4 |
| D07 four provider abstractions | Partially cleared — all under `data/acquisition/`, still three protocols |
| D08 reporting performs I/O | **Cleared and enforced** — Phase 7 |
| D09–D15 | **Cleared** |
| D16 unregistered `main()` | **Cleared** — Phase 8 |
| D17 `api.py` monolith | **Cleared** — Phase 8 |
| D18 two screener generations | Documented; retire/migrate escalated as E3 |
| D19, D20 | **Cleared** |
| D21 root/package name collisions | Partially cleared — `output/` and `config/` gone; `data/` remains by decision D-5 |
| D22 research on the runtime path | **Cleared and enforced** |
| D23 duplicated helpers | Mostly cleared — `utc_now`×3, `_copy_errors`×5, `_model_dump`×4, JSON emission ×10 all collapsed |
| D24 LangGraph required-but-optional | **Cleared** — Phase 7 |
| D25 no linter | **Cleared** (check-only) |
| D26–D28 | **Cleared** |

---

## 8. Verification performed

Run after every extraction, and again at the end:

| Gate | Result |
|---|---|
| Full suite | 815 passed, 13 failed (environmental, unchanged), 7 skipped, 31 subtests |
| Golden view + `phase0_baseline.json` | **Byte-identical to `pre-restructure`** |
| Replay corpus | All 6 loadable manifests replay to their `pre-restructure` digests |
| Version constants | All 17 pinned and unchanged |
| Boundary test | Passing; `scoring/` and `research/` hard-enforced; `contracts/` and `reporting/` I/O-free |
| Import closure | `platform.paths` ≤ 5; four entry points load zero research modules |
| Import side effects | Enforced, zero exceptions |
| ruff | Clean |
| All 11 console scripts `--help` | Pass |
| `python -m investment_research --help` | Pass |
| `main.py` import + FastAPI app construction | Pass |
| HTTP OpenAPI paths + component schemas | **Identical to the pre-split capture** |
| `GET /`, `GET /api/tickers`, `GET /docs` | 200 / 200 / 200 |
| `alembic upgrade head` | No-op, no revision added |

**Not verified, because this environment cannot:** a warm-cache report run
making zero provider calls, PDF render inspection, and any model-scoring path.
`artifacts/models/**` contains only `.gitkeep`, so the inference contract
extracted in `5024525` is verified by structure and by test, not by executing a
scored model. **Running the model path with artifacts present is the first
thing the next session should do.**

---

## 9. Risks for the next session

1. **Do not treat the 13 failing tests as migration damage.** They fail
   identically at `pre-restructure`. Installing model artifacts and populating
   `runtime/cache/india_ingestion.sqlite` is the fix; changing the tests is not.
2. **The model-scoring path has still never been executed here.** The inference
   contract (`analysis/fundamental/{inference,ensemble,price_features,
   artifact_promotion}.py`) is byte-faithful to what it replaced and research
   imports it back, so training and inference cannot diverge — but that is an
   argument, not a measurement. Exercise it with artifacts present.
3. **Never regenerate `golden_india_long_term_view.json`, `phase0_baseline.json`,
   or `replay_corpus_baseline.json` to make a diff pass.** If any changes, the
   change is wrong. That is the entire point of having them.
4. **The remaining 53 violations are a mechanism change, not a move.** Treat
   `analysis/ → data/` as an injection refactor with its own tests, not as
   relocation.
5. **E4 (India live model features) is a data/model change wearing structural
   clothing.** It changes published scores. It needs the parity harness and a
   walk-forward re-run, not a refactor.

---

## 10. Rollback

- Tag `pre-restructure` marks the pre-migration state.
- One commit per logical step; `git revert` of any single commit is clean.
- Every move used `git mv` where the file survived, so `git log --follow` works.
- `runtime/decision_history.sqlite`, the 7 manifests, and `tests/fixtures/` were
  copied outside the working tree before any change, and all three are
  byte-identical to their `pre-restructure` state.
