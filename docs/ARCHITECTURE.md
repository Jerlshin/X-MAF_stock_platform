# Architecture

**Status:** living document. Updated at the end of each migration phase.
**Target:** `docs/ARCHITECTURE_RESTRUCTURE_MASTER_PLAN.md`
**Progress:** `docs/ARCHITECTURE_MIGRATION_STATUS.md`

This file describes the architecture **as it currently exists**, not as it is planned to exist.
Anything not yet delivered is marked as such.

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

## 3. Target layer order

```text
 9  research/          offline; nothing below may import it
 ────────────────────────────────────────────────────────────
 8  interfaces/        cli · http · web
 7  pipeline/          state · graph · nodes · assembly · manifest · replay · metrics
 ────────────────────────────────────────────────────────────
 6  reporting/         view models · terminology · renderers          [no I/O]
 5  scoring/           combiner · rules · horizon · confidence · labels [contracts only]
 4  analysis/          fundamental · regime · sentiment · ownership · capital · valuation
 ────────────────────────────────────────────────────────────
 3  data/              store · acquisition · ingestion · projection · reference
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

## 4. Delivered so far

| Boundary | Status |
|---|---|
| `platform/` | **Delivered.** `paths`, `environment`, `native_runtime`, `time`, `settings/{storage,india_provider,runtime}`. |
| `contracts/` | **Delivered.** `evidence`, `fundamentals`, `regime`, `scoring`, `sentiment`, `ownership`, `reporting`, `coverage`, `periods`, `market`, `narration`, `versions`. |
| `data/` | **Delivered structurally.** `store/`, `reference/`, `acquisition/{india,us,feeds,web_search}`, `projection/india/`, `ingestion/{bhavcopy,…}`, `snapshots/`, `evidence/`, `ownership/`, `imports/`. Four canonical-store bypasses remain open. |
| `analysis/` | **Delivered.** `fundamental/`, `regime/`, `sentiment/`, `ownership/`, `narration/`, plus reserved `chart/ macro/ risk/ portfolio/`. |
| `scoring/` | **Delivered and enforced.** Imports only `contracts/` and `platform/`. |
| `reporting/` | **Not yet extracted.** Lives as `orchestration/reports/`, and still performs I/O. |
| `pipeline/` | **Not yet extracted.** Lives as `orchestration/`, with `live_runner.py` still a god-module. |
| `interfaces/` | **Not yet extracted.** `cli.py` and `api.py` at package root; 8 CLIs embedded in data modules. |
| `research/` | **Delivered structurally.** `models/`, `panels/`, `datasets/`, `evaluation/`, `diagnostics/`, `backtesting/`. Not yet isolated — 16 runtime modules still import it. |

### Measured effect

| Module | Top-level import closure before | after |
|---|---:|---:|
| `paths` | 159 | 5 |
| `config.storage` | 159 | 9 |
| `data.store.engine` | 159 | 9 |
| `orchestration.reports.retail_view` | 162 | 15 |
| `data.news.cli` | 160 | 27 |
| `data.ingestion.india_pipeline` | 164 | 38 |

Recorded architectural violations: **84 → 71**. Deferred internal imports:
**52 → 48**.

### Enforcement status

| Mechanism | Status |
|---|---|
| Import-boundary test | **Delivered** — `tests/test_architecture_boundaries.py`, recording mode + hard rule for `scoring/` |
| Import-closure test | **Delivered** — `tests/test_import_closure.py` |
| Import side-effect test | **Delivered and enforced with no exceptions** — `tests/test_no_import_side_effects.py` |
| Version pinning | **Delivered** — `tests/test_contract_versions.py` |
| Linter | **Delivered** — `[tool.ruff]`, check-only, `select = ["F"]` |
| Type checker | Not configured (planned, non-blocking) |

## 5. Invariants that constrain every change

These hold today and must survive every phase.

- **Cache-first.** No provider call without an explicit request. Scheduled jobs own refresh.
- **Point-in-time.** Period end, filing/availability date, membership period, sector availability,
  and price as-of are distinct fields; every decision-date lookup applies `filing_date <= decision_date`.
- **Fail closed.** Missing evidence stays unavailable — never zero, never backfilled from current data.
- **Presentation ≠ scoring.** Phase 6–8 output is display-only and must not change the combined
  score, published label, or canonical digest.
- **Replay determinism.** Manifests capture scoring inputs, component hashes, evidence digests, and
  policy versions; replay verifies the expected digest with zero provider calls.
- **One typed view.** Retail, analyst, API, and PDF render from one view model; audience changes
  detail, never score.
- **Version bumps.** A semantic change to scoring/confidence/label policy or a serialized view
  requires bumping its version constant. **A structural move is not a semantic change** — the
  restructure bumps nothing.
- **Native runtime.** `configure_native_runtime()` runs at package import, before any scientific
  import, and caps OpenMP/BLAS threads. This fixes a real macOS process abort and must not be
  deferred or reordered.

## 6. Known deviations from the target

Tracked in `docs/ARCHITECTURE_MIGRATION_STATUS.md`. The load-bearing ones today:

- `orchestration/live_runner.py` is still the composition root **and** model-safety
  gating, an ownership write path, artifact writing, and the API's ticker catalog.
- `orchestration/reports/` still reads databases and constructs a network provider
  during rendering.
- 16 runtime modules still import `research/`, so the training stack has not left
  the runtime import closure.
- 78 compatibility shims remain at old module paths, each marked `SHIM`.
- Four canonical-store bypasses remain open (regime fallback, PDF chart provider,
  ownership refresh during a report run, India live model features).

## 7. File-size exemption

The target sets an 800-line ceiling per source file. One exemption is anticipated:
`reporting/render/pdf_layout.py` (currently `orchestration/reports/layered_pdf_report.py`, 1,632
lines), because it is a single cohesive page-layout routine whose split would obscure rather than
clarify. No other file carries an exemption.
