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
| `platform/` | **Not yet extracted.** `paths.py`, `environment.py`, `native_runtime.py` remain at package root. |
| `contracts/` | **Not yet extracted.** Types live in 8 modules across 5 packages. |
| `data/` | Partially correct. `data/store/` is canonical and well-designed; `providers`/`adapters`/`ingestion` are correct in direction but not yet renamed to `acquisition`/`projection`. `data/reference/` does not exist. |
| `analysis/` | **Not yet extracted.** Lives as `agents/`, `orchestration/regime/`, `xmaf/.../sentiment_node/`. |
| `scoring/` | **Not yet extracted.** Lives as `orchestration/combiner/`. |
| `reporting/` | **Not yet extracted.** Lives as `orchestration/reports/`, and still performs I/O. |
| `pipeline/` | **Not yet extracted.** Lives as `orchestration/`, with `live_runner.py` as a 1,733-line god-module. |
| `interfaces/` | **Not yet extracted.** `cli.py` and `api.py` at package root; 8 CLIs embedded in data modules. |
| `research/` | **Not yet extracted.** Training/dataset code interleaved in `data/fundamental/` and `models/`. |

### Enforcement status

| Mechanism | Status |
|---|---|
| Import-boundary test | **Delivered** (Phase 1) — `tests/test_architecture_boundaries.py`, recording mode |
| Import-closure test | **Delivered** (Phase 1) — `tests/test_import_closure.py` |
| Import side-effect test | **Delivered** (Phase 1) — `tests/test_no_import_side_effects.py` |
| Linter | **Delivered** (Phase 1) — `[tool.ruff]`, check-only, non-reformatting |
| Type checker | Not configured (planned Phase 9, non-blocking) |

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

- `orchestration/live_runner.py` is the composition root **and** reference data, path constants,
  model-safety gating, an ownership write path, artifact writing, and the API's ticker catalog.
- Three modules import *upward* into `live_runner` via deferred imports to break cycles.
- `orchestration/reports/` reads databases and constructs a network provider during rendering.
- `orchestration/combiner/` (scoring policy) imports an output formatter and a data-access module.
- Training/dataset code sits inside the runtime import closure.
- Four parallel provider abstractions exist.

## 7. File-size exemption

The target sets an 800-line ceiling per source file. One exemption is anticipated:
`reporting/render/pdf_layout.py` (currently `orchestration/reports/layered_pdf_report.py`, 1,632
lines), because it is a single cohesive page-layout routine whose split would obscure rather than
clarify. No other file carries an exemption.
