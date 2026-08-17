# Architecture

**Status:** living document. Describes the architecture **as it exists**, not as planned.
**Target:** `docs/ARCHITECTURE_RESTRUCTURE_MASTER_PLAN.md`
**Progress and open decisions:** `docs/ARCHITECTURE_MIGRATION_STATUS.md`

All nine boundaries of the plan now exist. What remains is listed in §6 and is
dependency cleanup within the delivered structure, not further relocation.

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

Secondary principle: **the market axis is confined to acquisition, projection, and reference.**
Analysis, scoring, reporting, and pipeline are market-neutral.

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
| `data/projection` | `platform`, `contracts`, `data.store` |
| `data/ingestion` | `platform`, `contracts`, `data.store`, `data.acquisition`, `data.reference` |
| `analysis/`, `scoring/`, `reporting/` | `platform`, `contracts` |
| `pipeline/` | `platform`, `contracts`, `data`, `analysis`, `scoring`, `reporting` |
| `interfaces/` | `platform`, `contracts`, `pipeline`, `data` (read-only query services) |
| `research/` | `platform`, `contracts`, `data`, `analysis` |

## 4. The boundaries as delivered

| Boundary | Contents |
|---|---|
| `platform/` | `paths`, `environment`, `native_runtime`, `time`, `serialization`, `cli_support`, `settings/{storage,india_provider,runtime,model_artifacts}` |
| `contracts/` | `evidence`, `fundamentals`, `regime`, `scoring`, `sentiment`, `ownership`, `reporting`, `coverage`, `periods`, `market`, `narration`, `versions` |
| `data/` | `store/`, `reference/`, `acquisition/{india,us,feeds,web_search}`, `projection/india/`, `ingestion/{bhavcopy,…}`, `snapshots/`, `evidence/`, `ownership/`, `imports/` |
| `analysis/` | `fundamental/`, `regime/`, `sentiment/`, `ownership/`, `narration/`, `capital_returns`, `valuation`, `long_term`, plus reserved `chart/ macro/ risk/ portfolio/` |
| `scoring/` | `engine`, `rules`, `confidence`, `label_policy`, `labels`, `dimensions` |
| `reporting/` | `retail_view`, `terminology`, `health_bands`, `quality`, `news_digest`, `render/{markdown,pdf_primitives,pdf_layout}` |
| `pipeline/` | `state`, `graph`, `nodes/`, `metrics`, `manifest`, `replay`, `runner`, `assembly/{config,inputs,model_features,ownership,evidence,artifacts,diagnostics}` |
| `interfaces/` | `cli/` (10 entry points), `http/{app,schemas,worker,deps,routers/}` |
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
| `reporting.retail_view` | 162 | 15 |
| `interfaces.cli.news` | 160 | 32 |
| `data.ingestion.india_pipeline` | 164 | 35 |
| `interfaces.http.app` | — | 53 |
| `pipeline.runner` | — | 174 |

**No runtime entry point loads any module from `research/` or the dataset
builder.** That is measured by execution, not inference:
`tests/test_import_closure.py` imports `pipeline.runner`, the report CLI, the
HTTP app, and the India ingestion pipeline in fresh subprocesses and asserts
`sys.modules` contains none.

Recorded architectural violations: **84 → 53**. Deferred internal imports: **52 → 46**.
Compatibility shims: **110 → 0**.

### Enforcement

| Mechanism | Status |
|---|---|
| Import-boundary test | `tests/test_architecture_boundaries.py` — recording mode, hard rule for `scoring/`, hard rule for `research/` with a one-entry allow-list |
| I/O-free layers | `contracts/` and `reporting/` may import no database, HTTP, or provider library |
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

Full detail, including the decision record, is in `docs/ARCHITECTURE_MIGRATION_STATUS.md`.

- **53 recorded boundary violations remain**, concentrated in `analysis/ → data/`
  (23 edges). Closing those means giving the analytical engines injected readers
  instead of direct store access — a consolidation pass, not a relocation, and
  deliberately not started here.
- `reporting/retail_view.py` computes the three display-only analytics inline
  rather than reading them from state, so it imports `analysis/`. Moving the
  computation into the report node changes *when* they are computed for every
  caller of `build_retail_report_view`.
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
| `reporting/retail_view.py` | 1,234 | The single typed view every audience renders from. |
| `data/ingestion/india_pipeline.py` | 853 | Stage sequencing for the bootstrap pipeline. |
