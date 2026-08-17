# Architecture

**Status:** living document. Describes the architecture **as it exists**, not as planned.
**Target:** `docs/ARCHITECTURE_RESTRUCTURE_MASTER_PLAN.md`
**Progress and open decisions:** `docs/ARCHITECTURE_MIGRATION_STATUS.md`

All nine boundaries of the plan exist, and the consolidation pass that §6 used
to defer has been taken. What remains is listed in §6, together with the reason
each surviving exception is accepted; every one of them is recorded by name in
`tests/test_architecture_boundaries.py::VIOLATION_REASONS`.

---

## 1. What this system is

A deterministic, point-in-time, replayable equity-research report engine. Its defining property is
that the same inputs must produce the same score, the same label, the same digest, and the same
document, with zero network calls, indefinitely. Manifests, component hashes, evidence digests,
policy version constants, fail-closed evidence handling, and the separation of presentation from
scoring all exist to defend that property.

## 2. Organising principle

**Boundaries are drawn by allowed side effects, not by subject matter.**

Every invariant is an assertion about effects — *cache-first* (who may open a socket),
*point-in-time* (who may read past a decision date), *fail-closed* (who may synthesise a value),
*replay determinism* (who may read a clock, an environment, or a disk), *presentation ≠ scoring*
(who may write back into scored state). Effect-scoped boundaries turn each of those into an import
rule a test can check. Subject-scoped boundaries can express none of them.

Secondary principle: **the market axis is meant to be confined to acquisition, projection, and
reference.** It is not, and the audit of 2026-08-17 measured where it escapes — see
`docs/FINAL_ARCHITECTURE_AUDIT.md` §13. `scoring/` and `reporting/` are genuinely market-neutral.
`analysis/` and `pipeline/` are not: `pipeline/runner.py` and three `assembly/` modules branch on
`market == "INDIA"` in eight places, and two `analysis/fundamental/` modules append `.NS`
literally. Adding a third market is a change to those branches, not a new projection module. Stated
here as an aspiration rather than a fact so nobody plans against it.

## 3. Layer order

```text
 9  research/          offline; nothing below may import it
 ────────────────────────────────────────────────────────────
 8  interfaces/        cli · http
 7  pipeline/          state · graph · nodes · assembly · runner · manifest · replay · metrics
 ────────────────────────────────────────────────────────────
 6  reporting/         view models · terminology · renderers          [no I/O]
 5  scoring/           combiner · rules · confidence · labels          [contracts only]
 4  analysis/          fundamental · regime · sentiment · ownership · capital · valuation
 ────────────────────────────────────────────────────────────
 3  data/              store · acquisition · ingestion · projection · reference · domain stores
 2  contracts/         all cross-boundary types + version constants    [no I/O]
 1  platform/          paths · env · settings · time · serialization   [stdlib only]
```

### Import allow-list

| Layer | May import |
|---|---|
| `platform/` | *(stdlib only)* |
| `contracts/` | `platform` |
| `data/store`, `data/reference` | `platform`, `contracts` |
| `data/acquisition` | `platform`, `contracts`, `data.store`, `data.reference` |
| `data/projection` | `platform`, `contracts`, `data.store`, `data.reference` |
| `data/ingestion` | `platform`, `contracts`, `data.store`, `data.acquisition`, `data.reference`, `data.projection`, domain stores |
| `analysis/`, `scoring/`, `reporting/` | `platform`, `contracts` |
| `pipeline/` | `platform`, `contracts`, `data`, `analysis`, `scoring`, `reporting` |
| `interfaces/` | `platform`, `contracts`, `pipeline`, `reporting`, `data` (read-only query services) |
| `research/` | `platform`, `contracts`, `data`, `analysis` |

Three entries changed in the consolidation pass, each for a reason recorded
beside it in `tests/architecture_rules.py`:

- **`data/projection` may read `data/reference`.** Projection's job is
  market-specific normalisation and the reference vocabulary is what it
  normalises *to*; both of its neighbours already read it. This was paid for by
  making `data/reference` an I/O-free layer — the alias store, the one module
  there that opened a socket and a database, moved to `data/evidence/`.
- **`data/ingestion` may write to the domain stores.** Ingestion's defining
  effect is "acquire, normalise, persist". Forbidding `ownership_refresh.py` and
  `peer_refresh.py` to name the store they write to only pushes the write back
  up into `analysis/`.
- **`interfaces` may import `reporting`.** The "one typed view" invariant states
  that the API renders from `reporting/retail_view.py`; the allow-list forbade
  exactly that, which would have forced a second JSON shape into the router.

## 4. The boundaries as delivered

| Boundary | Contents |
|---|---|
| `platform/` | `paths`, `environment`, `native_runtime`, `time`, `records`, `serialization`, `cli_support`, `settings/{storage,india_provider,runtime,model_artifacts}` |
| `contracts/` | `evidence`, `fundamentals`, `factor_definitions`, `regime`, `scoring`, `sentiment`, `ownership`, `reporting`, `metric_names`, `coverage`, `periods`, `market`, `narration`, `versions` |
| `data/` | `store/`, `reference/`, `acquisition/{india,us,feeds,web_search}`, `projection/india/`, `ingestion/{bhavcopy,…}`, `snapshots/`, `evidence/`, `ownership/`, `imports/` |
| `analysis/` | `fundamental/` (incl. `dimensions`), `regime/`, `sentiment/`, `ownership/`, `narration/`, `capital_returns`, `valuation`, `long_term`, `model_integrity`, plus reserved `chart/ macro/ risk/ portfolio/` |
| `scoring/` | `engine` (the combiner), `rules`, `confidence`, `label_policy`, `labels` |
| `reporting/` | `retail_view`, `terminology`, `health_bands`, `quality`, `news_digest`, `render/{markdown,pdf_primitives,pdf_layout}` |
| `pipeline/` | `state`, `graph`, `nodes/`, `metrics`, `manifest`, `replay`, `runner`, `assembly/{config,inputs,model_features,ownership,evidence,artifacts,diagnostics}` |
| `interfaces/` | `cli/` (9 modules, 9 console scripts; 11 in total with the 2 pointing at `research/`), `http/{app,schemas,worker,deps,routers/}` |
| `research/` | `models/`, `panels/`, `datasets/`, `evaluation/`, `diagnostics/`, `backtesting/` |

`investment_research.api` is retained as a **stable alias**, not a shim:
`uvicorn investment_research.api:app` is documented and is not one of the
breaking changes the plan permits.

### Measured effect

Top-level import closure, in internal modules:

| Module | Before the restructure | Now |
|---|---:|---:|
| `platform.paths` | 159 | 4 |
| `platform.settings.storage` | 159 | 6 |
| `data.store.engine` | 159 | 9 |
| `reporting.retail_view` | 162 | 17 |
| `interfaces.cli.news` | 160 | 34 |
| `data.ingestion.india_pipeline` | 164 | 38 |
| `interfaces.http.app` | — | 53 |
| `pipeline.runner` | — | 175 |

**No runtime entry point loads any module from `research/` or the dataset
builder.** That is measured by execution, not inference:
`tests/test_import_closure.py` imports `pipeline.runner`, the report CLI, the
HTTP app, and the India ingestion pipeline in fresh subprocesses and asserts
`sys.modules` contains none.

Recorded architectural violations: **84 → 53 → 32**. Deferred internal imports: **52 → 46 → 45**.
Compatibility shims: **110 → 0**. Every one of the 32 survivors now carries a
written reason, enforced by `test_every_recorded_violation_has_a_reason`.

### Enforcement

| Mechanism | Status |
|---|---|
| Import-boundary test | `tests/test_architecture_boundaries.py` — recording mode, hard rule for `scoring/`, hard rule for `research/` with a one-entry allow-list |
| Reviewed debt | `test_every_recorded_violation_has_a_reason` — a recorded violation with no written reason fails, and so does a reason for an edge that no longer exists |
| I/O-free layers | `contracts/`, `reporting/`, and `data/reference/` may import no database, HTTP, or provider library |
| Documentation drift | `tests/test_documentation_paths.py` — every path the current handbooks name must exist |
| Unused imports | `ruff` enforces F401; deliberate re-exports carry `# noqa: F401` with the reason |
| Import-closure test | `tests/test_import_closure.py` — per-module ceilings plus the research-free entry-point check |
| Import side-effect test | `tests/test_no_import_side_effects.py` — enforced with no exceptions |
| Version pinning | `tests/test_contract_versions.py` — all 17 constants |
| Replay invariance | `tests/test_replay_corpus.py` — the 7 committed manifests, by value |
| Public surface | `tests/test_pipeline_public_surface.py`, `tests/test_http_surface.py`, `tests/test_console_scripts.py` |
| Graph backends | `tests/test_graph_backend_equivalence.py` — LangGraph and the fallback run the same node order |
| Linter | `[tool.ruff]`, check-only, `select = ["F"]` |
| Type checker | Not configured |

## 5. Invariants that constrain every change

- **Cache-first.** No provider call without an explicit request. Scheduled jobs own refresh.
- **Point-in-time.** Period end, filing/availability date, membership period, sector availability,
  and price as-of are distinct fields; every decision-date lookup applies `filing_date <= decision_date`.
- **Fail closed.** Missing evidence stays unavailable — never zero, never backfilled from current data.
- **Presentation ≠ scoring.** Phase 6–8 output is display-only and must not change the combined
  score, published label, or canonical digest. This is now structural: `scoring/` imports only
  `contracts/` and `platform/`, so the code that computes a published score cannot reach the
  capital-returns, valuation, or long-term engines at all.
- **Replay determinism.** Manifests capture scoring inputs, component hashes, evidence digests, and
  policy versions; replay makes zero provider calls and verifies its digest.
- **One typed view.** Retail, analyst, API, and PDF render from one view model; audience changes
  detail, never score.
- **Reporting performs no I/O.** No database read, no provider construction, no network. Evidence a
  report needs is gathered by `pipeline/assembly/evidence.py` and passed in.
- **Research is one-way.** Nothing outside `research/` imports it, with one recorded exception that
  must stay deferred.
- **Version bumps.** A semantic change to scoring/confidence/label policy or a serialized view
  requires bumping its version constant. **A structural move is not a semantic change** — the
  restructure bumped nothing.
- **Native runtime.** `configure_native_runtime()` runs at package import, before any scientific
  import, and caps OpenMP/BLAS threads. This fixes a real macOS process abort and must not be
  deferred or reordered.

## 6. Known deviations from the target

Full detail, including the decision record, is in
`docs/ARCHITECTURE_MIGRATION_STATUS.md`; what the consolidation pass changed and
why is in `docs/ARCHITECTURE_CONSOLIDATION_REPORT.md`.

- **32 recorded boundary violations remain**, each with a written reason in
  `VIOLATION_REASONS`. The largest remaining group is the live feature builders
  default-constructing `MarketDataService` and calling `build_regime_feature_frame`.
  Closing it means making those collaborators mandatory, which changes the public
  default of the model-feature path — a path that cannot be executed in a
  checkout without `artifacts/models/**`, and whose tests already fail for that
  reason. It is a data/model change, not a structural one.
- `reporting/retail_view.py` computes the three display-only analytics inline
  rather than reading them from state, so it imports `analysis/`. Moving the
  computation into the report node changes *when* they are computed for every
  caller of `build_retail_report_view`, including replay.
- The EXA feeder under `data/acquisition/feeds/feeders/` is an ingestion
  component by behaviour — it plans, budgets, and persists. Only
  `data/acquisition/web_search/exa.py` is transport. Moving it means moving the
  whole `feeds/` family, which the pipeline composes by name.
- Four canonical-store bypasses remain open (regime fallback, PDF chart
  provider, ownership refresh during a report run, India live model features).
  The last one changes published scores and is data-gated.
- `data/datasets/` was **not** renamed to `datasets/`. See the decision record.

## 7. File-size exemptions

The target sets an 800-line ceiling per source file. Four files exceed it:

| File | Lines | Why |
|---|---:|---|
| `research/datasets/builder.py` | 3,723 | Offline dataset builder. Off every runtime import closure; its split is research-internal work with no runtime payoff. |
| `reporting/render/pdf_layout.py` | 1,632 | One cohesive page-layout routine; splitting would obscure rather than clarify. The plan anticipated this exemption. |
| `reporting/render/pdf_primitives.py` | 1,292 | Drawing primitives for the same document. |
| `research/evaluation/india_dataset.py` | 1,235 | Offline evaluation report. Off every runtime closure. |
| `reporting/retail_view.py` | 1,225 | The single typed view every audience renders from. |
| `data/ingestion/india_pipeline.py` | 853 | Stage sequencing for the bootstrap pipeline. |
