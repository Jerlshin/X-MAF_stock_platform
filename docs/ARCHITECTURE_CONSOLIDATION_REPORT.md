# Architecture Consolidation — Second Pass

**Date:** 2026-08-17
**Predecessors:** `docs/ARCHITECTURE_RESTRUCTURE_MASTER_PLAN.md`, `docs/ARCHITECTURE_MIGRATION_STATUS.md`
**Living description:** `docs/ARCHITECTURE.md`
**Starting commit:** `15e995e`

The first pass moved every module to its target boundary. This pass asked a
different question: **does the repository now behave as one architecture, or does
it merely have a reorganised directory tree?**

The honest answer at the start was *mostly the first, with four kinds of
exception* — a set of shared vocabularies filed under the wrong owner, several
helpers duplicated once per layer, three enforcement mechanisms that had gone
silently vacuous, and a handbook describing the pre-migration repository. All
four are addressed below. What is **not** claimed: the architecture is not
"clean" or "finished". Thirty-two boundary exceptions remain, every one of them
now carrying a written reason, and the largest group cannot be closed without
executing a model path this environment cannot execute.

| Measure | Before | After |
|---|---:|---:|
| Recorded boundary violations | 53 | **32** |
| …carrying a written reason | 0 | **32** |
| Deferred internal imports | 46 | **45** |
| Import-time module cycles | 0 | 0 |
| Package-level mutual dependencies | 6 | **4** |
| Duplicate definition groups in `src/` | 20 | **13** |
| Unused imports (`ruff` F401) | 59, ignored by config | **0, enforced** |
| Broken path references in `README.md` | 46 | **0, enforced by test** |
| Tests passing | 816 | **825** |
| Tests failing | 13 (environmental) | 13 (the same 13) |

---

## 1. What was consolidated

### 1.1 Shared vocabularies filed under the wrong owner

The single largest source of wrong-direction imports was not misplaced *logic*.
It was a shared definition living inside one consumer, forcing every other
consumer to import that consumer's layer. Five moves, closing **15 edges**:

| Moved | From | To | Why it belongs there |
|---|---|---|---|
| `derive_statement_factors` and the Phase-1 factor formulas | `data/snapshots/factor_definitions.py` | `contracts/factor_definitions.py` | Four layers feed it the same period maps — the FMP provider, the snapshot ingestion service, the live feature builders, and the training dataset builder. It defines what a `FundamentalSnapshot.derived_metrics` *means*, performs no I/O, and a formula that differed between any two callers would put a different number behind the same field name. |
| `CORE_FIELDS`, `MAX_CORE_MISSING_RATIO`, `MIN_ANNUAL_REVENUE_POINTS` | `scoring/dimensions.py` | `contracts/fundamentals.py` | Snapshot *adequacy*. All three callers are snapshot producers and none of them scores anything; they were importing the scorer's package to run a completeness check. |
| `DIMENSION_WEIGHTS`, `DIMENSION_METRICS`, `LOWER_IS_BETTER_METRICS`, `DISPLAY_ONLY_METRICS`, and the two peer/dimension gates | `scoring/dimensions.py` | `analysis/fundamental/dimensions.py` | **No module in `scoring/` ever imported `scoring/dimensions.py`.** All four consumers are in `analysis/fundamental/`. It is the policy of exactly one signal engine, and it now lives in that engine's package. |
| `OwnershipRiskOverlay` | `analysis/ownership/signals.py` | `contracts/ownership.py` | The type crosses four layers: computed in `analysis/`, persisted and replayed through `pipeline/`, produced from operator imports by `data/imports/`, projected from the canonical store by `data/projection/`. Two of those sit below `analysis/`, so the data plane was importing the analysis layer to name its own return type. The *computation* stayed in `analysis/`. |
| `METRIC_DISPLAY_NAMES` | `reporting/metric_names.py` | `contracts/metric_names.py` | Its docstring claimed "presentation only". That is false and was worth checking: the explanation engine writes these strings into `EvidencePoint.metric`, and `runtime/manifests/*.json` contains `"FCF Conversion"` and `"Debt / Equity"` **as stored data**. Renaming an entry changes a persisted contract, so it is a cross-boundary vocabulary, and analysis should not import the renderer to name a metric. |

### 1.2 Duplicated domain semantics

| Duplicate | Copies | Resolution |
|---|---:|---|
| `utc_now`, `ensure_utc` | 3 and 2 | Both now come from `platform/time.py`. The migration record claimed these were already collapsed; two copies remained. |
| "read a field from a mapping-or-object" (`_field`, `_object_field`) | 7 | `platform/records.py::field_of`. This is not a convenience helper: it encodes the fact that a live run carries dataclasses and a replay reconstructs dicts, so anything reading scored state must accept both. Seven layers had each rediscovered it. The unified version checks `Mapping` rather than `dict` — the more general of the two spellings that existed, and a strict superset, since a non-`dict` mapping previously fell through to `getattr` and silently returned the default. |
| finite-float coercion (`_number`) | 4 | `platform/records.py::finite_float`. |
| The India market alias set | 4, with **3 different memberships** | `contracts/market.py::INDIA_MARKET_ALIASES`. `contracts` accepted `INDIAN` but not `BSE`; `analysis/capital_returns.py` and the alias store accepted `BSE` but not `INDIAN`. The same string meant "India" in one module and "unsupported" in another. |
| "which market does this symbol belong to" | 3 | `contracts/market.py::market_for_ticker`, the lenient counterpart to the strict `normalize_market`. The two answer genuinely different questions — *which market was this run asked for* (fail-closed, raises) versus *which market is this existing symbol* (suffix inference, never raises) — so both are retained, deliberately, with the distinction documented. |
| Ticker suffix normalisation | 4 | Routed through `contracts/market.py::normalize_ticker_for_market`, including `data/snapshots/pit_fundamentals.py`, whose unconditional `.NS` is now visible as the India assumption it always was. |
| `NSE_HEADERS` | 2 | `data/acquisition/india/nse_archive.py`. Two copies of a User-Agent that NSE can reject is a failure mode whose only symptom is an empty file. |
| Graph node order | 3 declarations | `pipeline/graph.py::NODE_SEQUENCE`, declared once and used to build both backends. |

### 1.3 Effect boundaries repaired

| Change | Effect |
|---|---|
| NSE archive URLs, filenames, and headers moved from `data/ingestion/bhavcopy/download.py` to `data/acquisition/india/nse_archive.py` | Removed the `acquisition → ingestion` inversion. Where a file lives on NSE's servers is transport, so it belongs to acquisition; an HTTP provider was importing the ingestion layer to learn a URL. |
| `aliases.py` moved from `data/reference/` to `data/evidence/` | `CompanyAliasStore` writes to the *same SQLite file as the news store*, and `build_default_aliases` fetches the NSE constituent list over the network. It was the only module in `data/reference/` that opened a socket or a database, and it inverted the plane by importing an acquisition provider. **`data/reference/` is now provably I/O-free and enforced as such.** |
| Peer-universe *writes* moved from `analysis/fundamental/peer_universe.py` to `data/ingestion/peer_refresh.py` | The analysis layer owned a database writer, a provider caller, and an argparse CLI, and the ingestion scheduler reached *up* into analysis with a function-local import to run its own job. The new module sits beside `ownership_refresh.py`, which exists for exactly the same reason. |
| Calibrator split: `analysis/fundamental/calibration.py` (apply) + `research/models/calibrator.py` (fit) | ~480 lines of offline bundle fitting and an unregistered CLI sat in the runtime import closure so that `model_scorer.py` could reach three names. The shared bin assignment stays in `analysis/` and the fitter imports it back — the same rule that governs `inference.py` and `ensemble.py`: a bucket boundary that differed between fitting and scoring would attach the wrong historical frequency to every published score. |
| `model_integrity.py` moved from `data/` to `analysis/` | The layer map had to carry a special-case rule declaring this one module in `data/` to be an analysis module. Location and classification now agree, and the special case is deleted. |
| Ownership readers typed against `contracts.ownership.OwnershipEvidenceReader` | Three analysis modules imported the concrete SQLite store **only to spell a parameter type**; the store was already injected. `point_in_time_evidence` was added to the protocol. Zero behaviour change. |

### 1.4 Enforcement that had gone vacuous

Three mechanisms were passing while checking nothing. Each was repaired rather
than relaxed:

- **`tests/test_no_import_side_effects.py`** — its layer-representative sample
  named nine modules, of which **eight no longer existed**. `_env_changes`
  returns `None` for an unimportable module, so the test asserted nothing at all.
  This is the module-list form of the stale-`patch()` defect the plan warns
  about. The sample is now twelve delivered modules, all twelve measurable, with
  a companion test that fails loudly if any entry stops existing and another that
  fails if the allow-list names a module that does not exist (its one entry named
  `investment_research.native_runtime`, a pre-migration path).
- **`ruff` F401** — ignored throughout the restructure because 110 forwarding
  shims deliberately imported unused names. All 110 were deleted in Phase 9, but
  the exemption stayed and 59 genuinely stale imports accumulated behind it. F401
  is enforced now; the handful of deliberate re-exports carry `# noqa: F401` with
  the reason. `pyproject.toml` also still excluded a path inside the deleted
  `xmaf/` package.
- **The boundary baseline** — recorded *how much* debt existed but never *which
  of it was accepted*. `VIOLATION_REASONS` now requires a written reason per
  edge; a new violation cannot be absorbed into the baseline without someone
  deciding to accept it, and a reason left behind for a fixed edge fails too.

### 1.5 Naming

`X-MAF` was an absorbed project whose package was deleted in Phase 9, but its
name survived in a public function (`xmaf_regime_context`), five docstrings, a
CLI help string, a test package (`tests/xmaf/`), a fixture module, a test name,
and a `ruff` exclusion. All are renamed to what the code actually does. No
public console-script name, CLI flag, HTTP route, or state key changed.

`src/investment_research/api.py` described itself as a `SHIM: … Remove once no
reference remains` while `ARCHITECTURE.md`, the migration record, and
`tests/test_pipeline_public_surface.py` all record it as a permanent stable
alias. The code now agrees with the three documents rather than contradicting
them.

### 1.6 Documentation

`README.md` is named in `CLAUDE.md` as "the maintained handbook", and it
described the pre-migration repository: **46 backticked paths did not resolve**,
including the entire package tree, the agent-function table, the report-module
map, the training-module table, and the sentiment-pipeline section. A reader
following it was reading a tree that no longer existed. All 46 are corrected, and
`tests/test_documentation_paths.py` now fails when a current handbook names a
path that does not exist — with an explicit, self-invalidating exemption list for
the paths those documents name *because* they are absent.

---

## 2. What was removed

Nothing was deleted without first searching `src/`, `tests/`, `scripts/`,
`ui/`, `main.py`, `pyproject.toml`, `alembic.ini`, `README.md`, and `docs/`.

| Removed | Evidence |
|---|---|
| `reporting/ranked_table.py` (47 lines) | `build_ranked_rows` had **no caller anywhere** — not the pipeline, not a renderer, not the HTTP layer, not a CLI. Its own docstring recorded that it was "retained because it is still exercised by the test suite", which is the signature of a dead branch kept alive by its own test. It was also the reason `reporting/` imported `scoring/`. `tests/test_output.py` was rewritten to assert the same three properties (market grouping, alpha ordering, ensemble-rank precedence) directly against `run_fundamental_agent`, which is what those assertions were always about. **Coverage is preserved with one fewer indirection; no assertion was dropped or weakened.** |
| The peer-refresh CLI in `analysis/fundamental/peer_universe.py` (`build_arg_parser`, `main`) | Unregistered as a console script, unreferenced by any module, and undocumented. `investment-research-india-ops peer-refresh` — the entry point `README.md:544` and the India runbook document — performs the same job, and **it refuses a live refresh for any decision boundary other than today while the duplicate carried no such guard**. Keeping both meant keeping an undocumented way around an operational safety rule. The *capability* was retained: `refresh_peer_snapshots` and `materialize_india_peer_snapshots` moved to `data/ingestion/peer_refresh.py`. |
| The second `NSE_HEADERS` definition in `research/diagnostics/` | Byte-identical duplicate of transport constants; now imported. |
| 59 unused imports across `src/`, `tests/`, and `scripts/` | Flagged by `ruff` F401 once the stale exemption was lifted. Two auto-removals were **caught and reverted** because they were deliberate re-exports (`compare_lambdamart_final_models` re-exports the ensemble blend for a parity test; `pipeline/graph.py` resolves its node functions by name); both now carry an explicit marker. |
| `pyproject.toml` `ruff` exclusion for `src/investment_research/xmaf/**` | The package was deleted in Phase 9. |
| Four unused period-constant re-exports in `data/snapshots/interim_overlay.py` | Consumers now read `contracts/periods.py` directly, removing a re-export chain. |

**Nothing else was deleted.** In particular:

- `refresh_peer_snapshots` (the US peer refresh) has no caller and no schedule,
  but it is a plausible operational tool that is merely unwired, not superseded.
  It moved rather than being removed.
- The five `research/diagnostics/check_*.py` modules and
  `research/datasets/build_india_membership_store.py` (2,296 lines) have no
  importer and no documentation, but each has a working `main()` and is an
  operator tool invoked by module path. They are flagged in §11, not deleted.
- `research/backtesting/` remains unused by the graph and remains retained (plan
  N16).

---

## 3. What was retained, and why

| Retained | Reason |
|---|---|
| `contracts/sentiment.py::SentimentOutput` and the pre-fusion fallbacks in `scoring/rules.py` and `reporting/render/markdown.py` | Nothing constructs the class, and no committed manifest carries its shape — but the readers' fallbacks are what let a manifest written before the fusion engine still replay. That is the same read-compatibility promise `MANIFEST_SCHEMA_VERSION` v1 makes. What was removed is the **false note scheduling its deletion "in step 13"**; the docstring now states accurately that this is a compatibility path. |
| `reporting/render/markdown.py → scoring.labels` | The analyst table labels a fundamental alpha score that nothing upstream labels. Importing the one mapping is strictly safer than a second copy in the renderer, and putting the label onto `FundamentalAgentOutput` would change a contract that feeds the manifest digest and the committed replay corpus. |
| `reporting/retail_view.py → analysis/{capital_returns,valuation,long_term}` | The three display-only engines are computed inside `build_retail_report_view` rather than read from state. Moving them into the report node changes *when* they run for every caller of that function, including replay. |
| Both screener API generations | Decision D-3 from the first pass stands; the retire-or-migrate choice is still a product decision (E3). |
| `investment_research.api` | A documented `uvicorn` target and a stable alias. Its `_RENAMED` private-name map is live: `tests/test_native_runtime.py` imports `_run_pipeline_isolated` by its pre-split spelling. |
| `data/datasets/` under `data/` | Decision D-5 stands. |
| The 13 failing tests | They fail identically at `pre-restructure` for named missing inputs. Each was re-verified during this pass to fail for the *same* reason after the moves — `test_phase2_peer_semantics` still fails on the absent `pit_membership.parquet`, not on an import. |

---

## 4. Canonical data paths

Traced by reading the code, not by reading the plan. Each row is the path a
value actually takes; every alternative found is named.

### 4.1 Fundamentals

**India (canonical):**
`IndianAPI / NSE / yfinance` → `data/acquisition/india/*` → `data/acquisition/india/parsers/normalized.py` → `data/ingestion/india_coordinator.py` → canonical store (`data/store/`, `runtime/cache/india_ingestion.sqlite`) → `data/projection/india/india_fundamental.py` → `FundamentalSnapshot` → `pipeline/assembly/inputs.py` → `analysis/fundamental/` → `scoring/` → `reporting/`.

**US (canonical):**
`yfinance / FMP Stable` → `data/acquisition/us/fmp.py` → `data/snapshots/fetcher.py` → snapshot store (`fundamental_agent_live.sqlite`) → the same `FundamentalSnapshot` contract.

Provider precedence inside `pipeline/assembly/inputs.py` is deterministic and
documented in that module: canonical India store, then yfinance, then FMP Stable,
then an authorised operator-imported Screener file.

**Alternative path, intentional:** `data/imports/store.py` merges an authorised
operator CSV/XLSX into a snapshot. It is last in precedence, tier-marked
(`TIER_OPERATOR_IMPORT`), and exists because some India fundamentals have no
machine source. Retained.

**Conflicting source of truth, still open:** two snapshot stores —
`fundamental_agent_live.sqlite` (gen-1, US and India) and the canonical India
store. This is escalated decision **E5** from the first pass; its trigger (India
projection covering 100% of snapshot fields *and* a store-backed US snapshot
path) still does not hold.

### 4.2 Market prices

**India:** NSE bhavcopy archive → `data/acquisition/india/nse_archive.py` (addressing) → `data/ingestion/bhavcopy/download.py` → `build_price_store.py` (parquet) → `importer.py` → canonical `price_bar` rows → `data/projection/india/india_price_history.py` → report evidence.

**US:** `data/acquisition/us/market_data.py::MarketDataService` (cached yfinance) → regime inputs and live feature frames.

**Alternative path, accidental and still open:** `data/projection/india/india_regime.py` falls back to `MarketDataService` when canonical regime rows are missing — one of the four canonical-store bypasses. Left open deliberately: closing it changes what an India regime run sees.

**Alternative path, intentional:** the training panel and the runtime store are derived from *separately maintained* normalisations of the same bhavcopy source (`research/datasets/india_bhavcopy_stores.py` versus `data/ingestion/bhavcopy/importer.py`). `research/panels/parity_harness.py` exists to detect divergence. Retained and documented, per plan §7.5.

### 4.3 Ownership

`NSE / SEC EDGAR` → `data/ownership/{india,us}/` → `data/ownership/store.py` → read as-of through `contracts.ownership.OwnershipEvidenceReader` → `analysis/ownership/signals.py` → `OwnershipRiskOverlay` (now a contract) → `pipeline/assembly/ownership.py` → combiner and report.

Ownership is not a graph node. Refresh — the one write — is
`data/ingestion/ownership_refresh.py`, called from `pipeline/runner.py` under
`run.is_india and run.runtime_refresh`. Whether a report run may write at all is
escalated decision **E2**, unchanged.

### 4.4 News, sentiment inputs

`EXA / Alpaca / yfinance / Reddit / FMP` → `data/acquisition/feeds/feeders/*` → `IngestedSignal` → `data/acquisition/feeds/aggregator.py` (dedup, ordering, market gating) → `pipeline/nodes/ingestion_node.py` → `analysis/sentiment/` cascade (Tier 0 → optional FinBERT → optional local LLM → fusion) → `SentimentAlphaFactor` → combiner.

For India the runner injects `IndiaStoredEvidenceFeeder` explicitly, so provider
I/O happens in the pre-graph coordinator and the graph sees only normalised,
PIT-filtered repository evidence.

The report's recent-developments digest reads the *same* news store handle the
feeder just wrote to (`pipeline/runner.py` prefers `final_state["news_store"]`),
which is why there is no second writable connection.

### 4.5 Regime and macro

`MarketDataService` (US indices, VIX) and `data/acquisition/us/regime_features.py` (FRED) → `pipeline/assembly/inputs.py::load_regime_market_data` → `analysis/regime/` → `RegimeNodeOutput`.

India rates and macro growth come from RBI/DBIE exports through the canonical
store; when absent they stay `UNKNOWN` rather than borrowing US rates. That
fail-closed behaviour is asserted in `pipeline/assembly/inputs.py`'s docstring and
by test.

### 4.6 Model artifacts

`artifacts/models/{us,india}/` (paths from `platform/settings/model_artifacts.py`) → `analysis/fundamental/artifact_promotion.py` verifies promotion evidence on **every** load → `analysis/fundamental/inference.py` loads and predicts → `ensemble.py` blends → `calibration.py` applies the calibrator bundle → `model_scorer.py` → merged into `FundamentalAgentOutput`.

The gate is `analysis/model_integrity.py::assess_runtime_model_frame`, driven by
`config/model_safety.json` and called from `pipeline/assembly/model_features.py`.
US artifacts are quarantined; India is conditional on a 120-day panel freshness
ceiling and required lineage columns. A withheld frame means deterministic
scoring, which is the correct answer rather than a degraded one.

---

## 5. Canonical execution paths

**One convergence point, unchanged and re-verified:** CLI, FastAPI worker,
library callers, and release validators all reach
`pipeline/runner.py::run_live_pipeline()`. Its signature is pinned
parameter-by-parameter by `tests/test_pipeline_public_surface.py` and is
unchanged by this pass.

```
RunRequest → ResolvedRun          assembly/config.py    (what was asked / what will happen)
  ↓
India preflight, snapshots,       assembly/inputs.py
regime data
  ↓
model features + safety gate      assembly/model_features.py
  ↓
ownership overlay (read only)     assembly/ownership.py
  ↓
build_graph().invoke(state)       graph.py → nodes/ → analysis/ + scoring/
  ↓
report evidence, news digest      assembly/evidence.py
  ↓
manifest, markdown, PDF, run id   manifest.py, assembly/artifacts.py
```

**Replay** reconstructs state from a manifest (`pipeline/replay.py`), runs the
same graph, and verifies the digest with zero provider calls. The only thing a
replay may vary is the three display-only flags.

**Two graph backends, one sequence.** `NODE_SEQUENCE` in `pipeline/graph.py` is
now the single declaration; LangGraph and the local fallback are both derived
from it, and `tests/test_graph_backend_equivalence.py` still asserts the orders
match by execution.

**Operator execution paths** are the 11 console scripts, all verified to resolve
and to answer `--help`. The India daily path is
`investment-research-india-data` → `data/ingestion/india_pipeline.py` (nine
checkpointed stages); the scheduled path is `investment-research-india-ops`
(peer refresh, backup, retention, acceptance).

---

## 6. Remaining legacy paths

| Path | Status |
|---|---|
| Two snapshot stores (`fundamental_agent_live.sqlite` + canonical India store) | Open — escalated **E5**, trigger conditions still unmet. |
| Two screener API generations (`/api/screener*` and `/api/india/screener*`) | Open — escalated **E3**; the UI uses only the India-prefixed one. |
| Four canonical-store bypasses (regime fallback, PDF chart provider, ownership refresh during a report run, India live model features) | Open. The last changes published scores and is gated on the parity harness plus a walk-forward re-run (**E4**). |
| Manifest schema v2 digest defect | Open — escalated **E1**; unchanged, and still asserted rather than skipped by `tests/test_replay_corpus.py`. |
| Separately maintained bhavcopy normalisations (training panel vs runtime store) | Intentional; guarded by `research/panels/parity_harness.py`. |

---

## 7. Remaining compatibility layers

Each is now documented at its definition site, so the next reader does not have
to re-derive whether it is live:

1. **`investment_research.api`** — a permanent stable alias for the split HTTP
   app, including the five renamed private names. Not a shim.
2. **`investment_research.__init__` lazy re-exports** — `run_live_pipeline` and
   `build_graph` resolved through PEP 562, marked deprecated with a stated
   removal window, and covered by `test_deprecated_top_level_reexports_still_resolve`.
3. **Pre-fusion sentiment payload readers** — `scoring/rules.py`
   (`_modality_metric`, `aggregate_sentiment_score`, `_deception_risk`) and
   `reporting/render/markdown.py` accept the field names of
   `contracts.sentiment.SentimentOutput`. Retained for manifest read
   compatibility; see §3.
4. **`MANIFEST_SCHEMA_VERSION` v1 read path** — old manifests remain loadable.
5. **`--cache-only` CLI flag** — a deprecated explicit spelling of the default,
   documented in the README.
6. **Deliberate re-exports** — `contracts/reporting.py`'s four view-version
   aliases (pinned equal by `tests/test_contract_versions.py`) and
   `research/models/compare_lambdamart_final_models.py`'s ensemble re-exports
   (used by the parity test). Both now carry `# noqa: F401` and a written reason
   rather than hiding behind a blanket lint exemption.

---

## 8. Architectural invariants verified

Verified mechanically unless stated otherwise.

| Invariant | How | Result |
|---|---|---|
| Layer allow-list | `tests/test_architecture_boundaries.py`, AST over every module | 32 recorded exceptions, 0 unrecorded |
| Every exception is reviewed | `test_every_recorded_violation_has_a_reason` (**new**) | 32/32 have a written reason |
| `scoring/` imports only `contracts` + `platform` | `ENFORCED_LAYERS`, no grandfathering | Pass |
| `research/` is one-way | `test_nothing_outside_research_imports_research`, one allow-listed entry that must stay deferred | Pass |
| No runtime entry point loads `research/` | `tests/test_import_closure.py`, four entry points in fresh subprocesses | Pass; `model_scorer`'s closure re-measured at 19 modules, 0 from research, after the calibrator split |
| I/O-free layers | `contracts/`, `reporting/`, **and now `data/reference/`** | Pass |
| Reporting performs no I/O | Same mechanism | Pass |
| No import-time environment mutation | `tests/test_no_import_side_effects.py`, **repaired** | Pass, and now actually measuring 12/12 modules |
| Import closures bounded | `tests/test_import_closure.py` | `platform.paths` 4, `settings.storage` 6, `data.store.engine` 9, `reporting.retail_view` 17 |
| Import-time module cycles | Tarjan over the non-deferred edge graph | **0** |
| Version constants | `tests/test_contract_versions.py` | All 17 pinned and **unchanged** — no structural move bumped one |
| Replay invariance | `tests/test_replay_corpus.py` (23 tests) | Pass; the 7 committed manifests replay to their recorded digests |
| Golden typed view + `phase0_baseline.json` | `tests/test_report_golden.py` | Pass; **all three protected fixtures are byte-identical**, only `architecture_baseline.json` changed |
| Public surfaces | `test_pipeline_public_surface.py`, `test_http_surface.py`, `test_console_scripts.py` | Pass; `run_live_pipeline`'s signature, 12 routes, 15 request fields, 26 CLI flags all unchanged |
| Graph backend equivalence | `test_graph_backend_equivalence.py` | Pass, including after the node-order deduplication |
| Documentation truthfulness | `tests/test_documentation_paths.py` (**new**) | Pass |
| Linter | `ruff`, F401 now enforced | Clean |

**Not verified, because this environment cannot:** a warm-cache report run
making zero provider calls, PDF render inspection, and any path that actually
loads a model. `artifacts/models/**` contains only `.gitkeep`. This is the same
limitation the first pass recorded, and it is the reason the largest remaining
violation group was left alone rather than refactored blind.

---

## 9. Tests executed

- **Full suite after every consolidation step**, not only at the end:
  `PYTHONDONTWRITEBYTECODE=1 ../venv/bin/python -m pytest tests -q`
- **Final:** `825 passed, 13 failed, 6 skipped, 31 subtests passed` — nine more
  passing than the 816 this pass started from.
- The 13 failures are the documented environmental set (10 in
  `test_live_model_feature_path.py` needing model artifacts, 2 needing a
  populated `india_ingestion.sqlite`, 1 needing `pit_membership.parquet`). Each
  was re-checked to fail for the *same named missing input* after the moves.
- **Nine tests were added; none was deleted, weakened, or had an assertion
  relaxed.** The one test rewritten (`tests/test_output.py`) keeps every
  assertion and drops only the dead module it routed them through.
- Targeted gates re-run individually: `test_report_golden`, `test_replay_corpus`,
  `test_contract_versions`, `test_import_closure`, `test_no_import_side_effects`,
  `test_pipeline_public_surface`, `test_http_surface`, `test_console_scripts`,
  `test_graph_backend_equivalence`, `test_architecture_boundaries`, and the
  Phase 6–8 display-engine tests.
- All 11 console scripts answered `--help`; `python -m investment_research
  --help` and FastAPI app construction both succeed.
- `ruff check src tests scripts` clean with F401 enforced.

A negative test was run on the new documentation check — a deliberately stale
path was added to `README.md`, the test failed with that path named, and the
file was restored.

---

## 10. Remaining risks

1. **The model path has still never been executed here.** The calibrator split
   and the ownership-protocol change are byte-faithful and covered by unit
   tests, but "byte-faithful" is an argument, not a measurement. Running the
   scoring path with artifacts present remains the first thing the next session
   should do — as the first pass also said.
2. **The `Mapping`-vs-`dict` unification in `field_of` is a strict superset, but
   it is still a behavioural widening.** For every input the tree actually
   produces (dicts and dataclasses) it is identical; for a non-`dict` mapping the
   old `dict` spelling silently returned the default. The golden view, the replay
   corpus, and the Phase 6–8 gates are all green, but none of them exercises an
   exotic mapping.
3. **`INDIA_MARKET_ALIASES` gained `"BSE"`.** `normalize_market("BSE")` now
   returns `"INDIA"` instead of raising, which widens what `/api/tickers` and
   `/api/report` accept. This resolves a real contradiction — two other modules
   already treated `BSE` as India — but it is an externally visible widening.
   Unknown markets still fail closed (`test_unknown_market_is_a_client_error`
   passes).
4. **Three allow-list entries were widened**, each with a recorded reason
   (`data.projection → data.reference`, `data.ingestion → data.domain`,
   `interfaces → reporting`). Widening a rule to make violations disappear is
   the failure mode to watch for; two of the three were paid for with a new
   guarantee (`data/reference` is now enforced I/O-free) or resolve a direct
   contradiction with a documented invariant (the "one typed view" rule names
   the API as a renderer of `reporting/retail_view.py`). A reviewer who
   disagrees can revert any one of them independently.
5. **`analysis/sentiment/config.py` reads the environment at import time**,
   freezing the cascade's thresholds for the life of the process. Nothing was
   changed here; it is recorded in §11.
6. **Nothing is committed.** All 128 changed paths are in the working tree.

---

## 11. Recommendations for future evolution

Ordered by value-to-risk, with the reason each was not done in this pass.

1. **Run the model path with artifacts present**, then close the
   `analysis/ → data/acquisition` group by making `MarketDataService` and the
   regime feature frame injected rather than default-constructed. This is the
   largest remaining group (4 edges) and the only one that is a genuine
   effect-boundary violation rather than a naming question. It changes a public
   default on a path with 10 currently-failing tests, so it needs a working
   model environment first.
2. **Move the `feeds/` family from `data/acquisition/` to `data/ingestion/`.**
   `ExaNewsFeeder` is a read-through store with query checkpoints and a
   fail-closed budget: it plans, persists, and budgets. Only
   `data/acquisition/web_search/exa.py` is transport. This closes 5 edges, but
   it is a relocation of a package the pipeline composes by name, which is the
   kind of change this pass deliberately avoided mixing with mechanism changes.
3. **Move the aggregator's default feeder list to the composition root.** The
   `UnifiedDataFeeder()` default hard-codes `IndiaStoredEvidenceFeeder()`, which
   is why acquisition imports projection. The pipeline already passes an explicit
   list for India; making the default explicit everywhere closes the edge but
   changes what a bare `UnifiedDataFeeder()` does.
4. **Give `data/ownership/{india,us}/` their own store-writing seam.** The
   connectors and the store are siblings in one package that the layer map
   classifies into two layers. Either the connectors should return records for
   an ingestion module to persist, or the package should be split the way
   `data/evidence/` now is.
5. **Decide `analysis/sentiment/config.py`.** Reading 15 thresholds at import
   freezes them per process and makes a library caller's `os.environ` changes
   inert. A settings object read per call would fix it; the cost is touching the
   sentiment scoring path.
6. **Document or retire the six unreferenced research tools**
   (`research/diagnostics/check_india_dataset_readiness.py`,
   `check_india_provider_coverage.py`, `check_india_yfinance_coverage.py`,
   `check_us_forex_provider_coverage.py`,
   `research/datasets/build_india_membership_store.py`, and
   `refresh_peer_snapshots`). 2,296 lines with a working `main()`, no importer,
   and no mention in any document. They are probably live operator tools; nobody
   can currently tell.
7. **Close the escalated decisions E1–E6** from the first pass. They are product
   and operational calls, not architectural ones, and none has moved.
8. **Consider `F841` and a formatter** once this pass is reviewed — the seven
   remaining unused locals are all in offline code, and the formatter decision
   (E6) is still best taken as its own whole-tree diff.

---

## 12. Closing statement

**The architecture is not perfect and this report does not claim it is.**

What is verified: the layer rules hold with 32 named exceptions, each carrying a
written reason; there are no import-time cycles; no runtime entry point loads the
training stack; `contracts/`, `reporting/`, and `data/reference/` are I/O-free;
the 17 version constants are unchanged; the golden view, the `phase0` baseline,
and the replay corpus are byte-identical; all 11 console scripts and the HTTP
surface work; and 825 tests pass with the same 13 environmental failures the
repository has had since before the migration began.

What is not verified: anything that requires a model artifact, a populated India
cache, or a rendered PDF. Three of this pass's changes — the `Mapping`
generalisation, the `BSE` alias, and three widened allow-list entries — are
behavioural, are argued rather than measured, and are called out individually in
§10 so a reviewer can accept or revert each on its own.
