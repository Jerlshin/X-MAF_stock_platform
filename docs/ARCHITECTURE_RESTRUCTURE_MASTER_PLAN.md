# Architecture Restructure — Master Plan

**Date:** 2026-08-17
**Scope:** Whole repository — `src/`, `tests/`, `scripts/`, `docs/`, `config/`, `ui/`, `runtime/`, `artifacts/`, `data/`, root files
**Status:** Analysis and plan only. No file in this repository was modified, moved, renamed, or deleted to produce it.
**Method:** Full-tree read, AST-derived import graph (1,017 internal import edges, top-level vs deferred), reachability analysis from every entry point, and cross-reference of every document under `docs/` against the code it describes.

> **Execution caveat, stated up front.** This checkout has **no virtualenv, no installed package, no model artifacts, no datasets, and no populated runtime databases** (`artifacts/**` and `data/datasets/**` contain only `.gitkeep`; `runtime/cache/` is empty). The test suite was therefore **not executed in this session**. Every conclusion below is from static analysis and source reading. Phase 0 of the migration exists precisely to establish an executable baseline before anything moves.

---

## Table of contents

1. [Executive summary](#1-executive-summary)
2. [Current architecture](#2-current-architecture)
3. [Current dependency model](#3-current-dependency-model)
4. [Current architectural strengths](#4-current-architectural-strengths)
5. [Current architectural weaknesses](#5-current-architectural-weaknesses)
6. [Architectural debt inventory](#6-architectural-debt-inventory)
7. [Legacy / transitional subsystem analysis](#7-legacy--transitional-subsystem-analysis)
8. [Canonical execution and data paths](#8-canonical-execution-and-data-paths)
9. [Target architecture](#9-target-architecture)
10. [Target dependency rules](#10-target-dependency-rules)
11. [Target repository tree](#11-target-repository-tree)
12. [File-by-file migration matrix](#12-file-by-file-migration-matrix)
13. [High-risk migrations](#13-high-risk-migrations)
14. [Compatibility requirements](#14-compatibility-requirements)
15. [Test strategy](#15-test-strategy)
16. [Migration phases](#16-migration-phases)
17. [Validation gates for every phase](#17-validation-gates-for-every-phase)
18. [Rollback strategy](#18-rollback-strategy)
19. [Items explicitly NOT to change](#19-items-explicitly-not-to-change)
20. [Items that require human review](#20-items-that-require-human-review)
21. [Architectural invariants](#21-architectural-invariants)
22. [Definition of done](#22-definition-of-done)
23. [Final rationale for the chosen architecture](#23-final-rationale-for-the-chosen-architecture)

---

## 1. Executive summary

### 1.1 What this system actually is

Stripped of its directory names, this repository is a **deterministic, point-in-time, replayable equity-research report engine**. Its defining property is not "multi-agent" and not "LangGraph" — it is that *the same inputs must produce the same score, the same label, the same digest, and the same document, with zero network calls, forever*. Everything valuable in the codebase exists to defend that property: manifests, component hashes, evidence digests, policy version constants, fail-closed evidence handling, and the separation of presentation from scoring.

The current directory structure does **not** express that. It expresses the archaeology of three merged efforts: an original prototype (`agents/`, `output/`, `data/fundamental/datasetBuilder.py`), an absorbed sentiment project (`xmaf/`), and a recent, well-designed canonical data layer (`data/store/`, `data/providers/`, `data/ingestion/`, `data/adapters/`). Each generation added a layer without retiring the previous one.

### 1.2 The five findings that drive the target architecture

| # | Finding | Evidence |
|---|---|---|
| **F1** | **The package has no internal modularity at import time.** `src/investment_research/__init__.py:8-9` eagerly imports `build_graph` and `run_live_pipeline`. Because Python executes parent `__init__.py` first, importing *any* leaf module loads the whole tree. | Top-level import closure of `investment_research.paths` (a 60-line pure-path module) = **159 internal modules**, attempting `pandas, numpy, sqlalchemy, pydantic, requests, yfinance, transformers, torch-adjacent, spacy, praw, alpaca, sentence_transformers`. With a lazy `__init__`, the same closure is **2 modules**. |
| **F2** | **`live_runner.py` is a god-module holding six unrelated responsibilities**, and three lower layers reach *back up* into it via deferred imports to break the resulting cycles. | 1,733 lines; `run_live_pipeline()` takes **31 keyword arguments**; also owns ticker catalogs, DB path constants, model-safety gating, an ownership *write* path, artifact writing, and the API's ticker-listing service. Inverted imports: `agents/fundamental/peer_universe.py:540`, `data/ingestion/scheduler.py:270`, `data/news/aliases.py:383` → `orchestration.live_runner`. |
| **F3** | **Two persistence generations run side by side, and the canonical one has four verified bypasses.** | 7 SQLite databases + 2 parquet stores. Bypasses confirmed in current code: `agents/fundamental/live_india_feature_builder.py:30`, `orchestration/reports/pdf_report.py:415-417`, `orchestration/live_runner.py:48,1253` (parallel `NseOwnershipFetcher` → separate `ownership_live.sqlite`), `orchestration/live_runner.py:748-795` (regime falls back to `MarketDataService`). These are exactly the four gaps `docs/India_Data_Ingestion_Critical_Gap_Audit.md` §4.2 listed on 2026-08-11 and they are still open. |
| **F4** | **The "provider" concept is implemented four independent times**, which is the single largest obstacle to the documented multi-market future. | (a) `data/providers/base.py` `ProviderResult`/`ItemStatus`; (b) `xmaf/connectors/feeders/base.py` `BaseFeeder`; (c) ad-hoc clients in `data/fundamental/{fmp,market_data}.py` and inside `datasetBuilder.py` (`AlphaVantageClient`, `PriceLoader`, `SECFundamentalLoader`); (d) per-domain clients in `data/ownership/{india/nse,us/sec_edgar}.py`, `data/web_search/exa.py`. |
| **F5** | **The layering rules the project has already written down are not enforceable, because nothing checks them.** | `docs/US_Track_And_Chart_Agent_Guide.md` §2.1: *"Agents import from `data/store/repositories`. Agents never import from `data/providers`. Enforced in review, ideally by a test that greps for forbidden imports."* No such test exists. Meanwhile `orchestration/reports/report_evidence.py:11-13` reads repositories directly and `orchestration/reports/pdf_report.py:415` constructs a network provider. |

### 1.3 The chosen target, in one paragraph

Reorganise `src/investment_research/` along the axis that the invariants actually follow — **allowed side effects** — rather than along the axis of "what the code is about". Nine top-level boundaries: `platform/` (no domain knowledge), `contracts/` (no I/O at all), `data/` (all persistence and all network I/O, subdivided by effect: store / acquisition / ingestion / projection / reference), `analysis/` (pure transforms over contracts), `scoring/` (versioned deterministic composition, depends on contracts only), `reporting/` (strictly downstream, no I/O), `pipeline/` (execution topology and the composition root), `interfaces/` (CLI + HTTP + UI), and `research/` (offline ML lifecycle that nothing at runtime imports). Every boundary is justified by a distinct effect profile, a forbidden dependency that is currently violated, and a documented future change it isolates.

### 1.4 Cost, sequencing, and the honest recommendation

This is a ~260-source-file, 83k-LOC restructure. It is planned as **nine phases, each independently valuable, each independently revertible**, ordered so the highest benefit-to-risk work lands first:

- **Phase 1 alone** (lazy `__init__.py` + an import-boundary test) delivers most of F1's benefit in a handful of lines and permanently prevents regression. Do this even if nothing else proceeds.
- **Phases 2–4** (contracts, reference data, platform kernel) remove the three inverted dependencies and all seven package-level cycles without touching analytical behaviour.
- **Phases 5–7** (data-plane, analysis/scoring/reporting split, pipeline decomposition) carry the real risk and need the golden and replay gates green at every step.
- **Phases 8–9** (interfaces, research separation) are cleanup with low behavioural risk.

**Recommendation:** run Phase 0 → 4 as one committed programme. Phases 5–7 should be scheduled deliberately, because they touch scoring-adjacent code and the release policy freezes several published contracts. Phase 3 (`data/reference/`) is the highest-leverage single change after Phase 1.

---

## 2. Current architecture

### 2.1 Layer map as built

```text
┌──────────────────────────────────────────────────────────────────────────┐
│ ENTRY POINTS                                                             │
│  main.py → api.py │ cli.py │ __main__.py │ 10 console scripts            │
│  + ~15 unregistered argparse main() functions reachable only via -m      │
└───────────────────────────────┬──────────────────────────────────────────┘
                                ▼
┌──────────────────────────────────────────────────────────────────────────┐
│ orchestration/live_runner.py — 1,733 lines, 31 kwargs                    │
│  composition root · provider assembly · ticker catalog · path registry   │
│  · model-feature resolution + safety gate · ownership overlay AND        │
│  ownership refresh (write) · artifact writing · manifest lifecycle       │
└───────────────────────────────┬──────────────────────────────────────────┘
                                ▼
┌──────────────────────────────────────────────────────────────────────────┐
│ orchestration/graph.py — strictly linear, 6 nodes                        │
│  fundamental → ingestion → regime → sentiment → combiner → report        │
│  LangGraph when importable; _SimpleCompiledGraph fallback otherwise      │
│  State: StockOrchestratorState — 60 fields, TypedDict(total=False)       │
└───────────────────────────────┬──────────────────────────────────────────┘
        ┌───────────────────────┼───────────────────────┬─────────────────┐
        ▼                       ▼                       ▼                 ▼
   agents/fundamental    orchestration/regime    xmaf/state_machine   orchestration/
   (4,244 LOC)           (602 LOC)               /sentiment_node      combiner
                                                 (~3,900 LOC)         (2,022 LOC)
        │                       │                       │                 │
        └───────────────────────┴───────────────────────┴─────────────────┘
                                ▼
                    orchestration/reports (7,024 LOC)
                    typed view → Markdown / PDF / JSON
                                ▲
                                │ (reads DB + constructs providers — violation)
┌──────────────────────────────────────────────────────────────────────────┐
│ DATA (30,204 LOC)                                                        │
│  store/       canonical SQLAlchemy + Alembic (India)   ← newest, cleanest │
│  providers/   India only; formal ProviderResult contract                 │
│  ingestion/   coordinator, coverage, quality, bootstrap, scheduler       │
│  adapters/    canonical rows → agent contracts                           │
│  fundamental/ MIXED: runtime access + ~10k LOC offline dataset tooling   │
│  ownership/ news/ screener_import/ web_search/  per-domain SQLite stores │
└──────────────────────────────────────────────────────────────────────────┘
┌──────────────────────────────────────────────────────────────────────────┐
│ models/fundamental (5,528 LOC) — offline LambdaMART lifecycle            │
│ xmaf/connectors (news/social feeders) │ xmaf/{backtesting,comp_engines}  │
│ output/fundamental (51 LOC) — holds the label policy scoring depends on  │
└──────────────────────────────────────────────────────────────────────────┘
```

### 2.2 Size distribution

| Area | LOC | Share |
|---|---:|---:|
| `data/` | 30,204 | 36% |
| `tests/` | 18,646 | 22% |
| `orchestration/` | 12,978 | 16% |
| `xmaf/` | 7,564 | 9% |
| `models/` | 5,528 | 7% |
| `agents/` | 4,426 | 5% |
| `scripts/` | 2,567 | 3% |
| `config/`, `output/`, root modules | ~700 | <1% |
| **Total Python** | **83,200** | |

The five largest files account for 10,209 LOC (12% of the codebase): `datasetBuilder.py` (4,321), `live_runner.py` (1,733), `layered_pdf_report.py` (1,632), `pdf_report.py` (1,289), `evaluate_india_dataset.py` (1,235).

### 2.3 Persistence topology as built

| Store | Technology | Owner | Status |
|---|---|---|---|
| `runtime/cache/india_ingestion.sqlite` | SQLAlchemy + Alembic, Postgres-portable | `data/store/` | **Canonical** (Gen 2) |
| `runtime/cache/fundamental_agent_live.sqlite` | hand-rolled sqlite3 | `data/fundamental/store.py` | Gen 1, still authoritative for snapshots |
| `runtime/cache/ownership_live.sqlite` | hand-rolled sqlite3 | `data/ownership/store.py` | Gen 1, written by a parallel refresh path |
| `runtime/cache/news_live.sqlite` | hand-rolled sqlite3 | `data/news/store.py` | Gen 1, accumulating archive + cost ledger |
| `runtime/cache/screener_import.sqlite` | hand-rolled sqlite3 | `data/screener_import/store.py` | Gen 1, operator imports |
| `runtime/cache/tier2_verdicts.sqlite` | hand-rolled sqlite3 | `xmaf/.../cascade/tier2_llm.py:57` | Gen 1, LLM verdict cache |
| `runtime/decision_history.sqlite` | hand-rolled sqlite3 | `orchestration/combiner/label_policy.py:100` | Gen 1, **authoritative published-label state** |
| `runtime/cache/market_data/*.parquet` | parquet files | `data/fundamental/market_data.py:44` | Gen 1, price/FRED cache |
| `data/datasets/india/bhavcopy_stores/*.parquet` | parquet files | `data/fundamental/india_bhavcopy_stores.py` | Gen 1, training-panel source |

Nine persistence mechanisms across two generations, one of which (`decision_history.sqlite`) is committed to Git.

### 2.4 Interface surface as built

- **CLI:** 10 registered console scripts + `python -m investment_research` + 6 documented `python -m …` module invocations + ~15 unregistered `main()` functions. **36 `main()` functions and 23 `build_arg_parser()` functions** exist across the tree with no shared CLI scaffolding.
- **HTTP:** one 444-line `api.py` holding the FastAPI app, static mount, in-memory rate limiter, request/response models, a `spawn`-context worker, and 11 routes across three unrelated domains (report generation, screener, ingestion ops). No routers, no service layer, no dependency injection.
- **UI:** 1,859 lines of dependency-free HTML/CSS/JS served from `ui/`. It calls **only the legacy** `/api/india/screener*` endpoints; the newer `/api/screener*` generation has no client.

---

## 3. Current dependency model

### 3.1 Package-level dependency graph (internal edge counts)

```text
paths ◄──────────────────────── 37 modules      (the true kernel)
xmaf.connectors.schemas ◄────── 35              (evidence contract)
data.fundamental.schemas ◄───── 31              (fundamental contract)
data.store.{engine,base,records} ◄─ 28/26/25    (canonical store kernel)
orchestration.live_runner ◄──── 21              (god-module, imported *upward*)
config.storage ◄─────────────── 16
orchestration.regime.schemas ◄─ 16
data.fundamental.datasetBuilder ◄─ 15           (offline tool imported at runtime)
data.ownership.store ◄───────── 15
orchestration.run_manifest ◄─── 14
```

Directional summary of the significant package edges:

| From | To | Edges | Assessment |
|---|---|---:|---|
| `orchestration.live_runner` | everything (17 packages) | 38 | God-module fan-out |
| `data.ingestion` | `data.store` | 31 | **Correct direction** |
| `agents.fundamental` | `data.fundamental` | 21 | Agents reach into data access |
| `data.providers` | `data.store` | 12 | Correct (providers write) |
| `data.store.repositories.operations` | `data.providers.base` | 1 | **Inverted** — store depends on providers |
| `agents.fundamental.peer_universe` | `orchestration.live_runner` | 1 (deferred) | **Inverted** |
| `data.ingestion.scheduler` | `orchestration.live_runner` | 1 (deferred) | **Inverted** |
| `data.news.aliases` | `orchestration.live_runner` | 1 (deferred) | **Inverted** |
| `data.fundamental` | `models.fundamental` | 5 | **Inverted** — data imports training |
| `orchestration.combiner` | `output.fundamental` | 1 | **Inverted** — scoring imports an output formatter |
| `orchestration.reports` | `data.store`, `data.adapters`, `data.news` | 4 | **Inverted** — reporting performs I/O |

### 3.2 Cycles

**There are zero top-level import cycles.** Every package-level cycle is broken by a deferred (in-function) import. There are **81 deferred imports, 40+ of them internal**, and a substantial fraction exist solely to break a cycle rather than to defer an expensive load.

Seven package-level cycles, each broken by deferral:

| Cycle | Break point |
|---|---|
| `agents.fundamental` ↔ `orchestration.live_runner` | `peer_universe.py:540` (deferred) |
| `data.ingestion` ↔ `orchestration.live_runner` | `scheduler.py:270` (deferred) |
| `data.news` ↔ `orchestration.live_runner` | `aliases.py:383` (deferred) |
| `data.fundamental` ↔ `models.fundamental` | `datasetBuilder.py:3231,4285` (deferred) |
| `data.fundamental` ↔ `data.screener_import` | `fetcher.py:498,506` (deferred) |
| `data.adapters` ↔ `xmaf.connectors` | top-level both ways; broken only because `aggregator` imports the adapter and the adapter imports `feeders.base` (no true SCC at module granularity) |
| `data.providers` ↔ `data.store` | top-level both ways at package level; module-level acyclic |
| `reports.pdf_report` ↔ `reports.layered_pdf_report` | `pdf_report.py:452` (deferred) |

**Interpretation:** the module graph is acyclic *by construction discipline*, not by design. Deferred imports are being used as a cycle-breaking mechanism, which means the architecture is cyclic and the cycles have been pushed from import time to call time where no tool can see them.

### 3.3 Import-closure measurements

Because `investment_research/__init__.py` eagerly imports the pipeline:

| Import target | Actual top-level closure | Closure with a lazy `__init__.py` |
|---|---:|---:|
| `investment_research.paths` | 159 modules | **2** |
| `investment_research.config.storage` | 159 | **5** |
| `investment_research.data.store.engine` | 159 | **8** |
| `investment_research.orchestration.reports.retail_view` | 159 | **15** |
| `investment_research.data.ingestion.india_pipeline` | 159 | **34** |
| `investment_research.agents.fundamental.runner` | 159 | **43** |
| `investment_research.data.news.cli` | 159 | **61** |
| `investment_research.orchestration.live_runner` | 159 | 159 |
| `investment_research.cli` | 160 | 160 |

The tree is *already* structurally layered. One `__init__.py` collapses it.

### 3.4 Configuration and environment leakage

**72 direct `os.getenv` / `os.environ` reads across 15 packages**, of which only 2 are in the `config/` package.

| Package | Env reads | Typed settings? |
|---|---:|---|
| `xmaf/state_machine` | 24 | No |
| `agents/fundamental` | 17 | No |
| `xmaf/connectors` | 13 | No |
| `data/fundamental` | 4 | No |
| `orchestration/combiner` | 3 | No |
| `config/` | 2 | **Yes** (`StorageSettings`, `IndiaDataSettings`) |
| others (8 packages) | 9 | No |

Two specific defects:

1. **`agents/fundamental/llm_provider.py` ships a private dotenv parser and executes it at module import** (`load_env_file()` at module scope, writing `os.environ[key] = value` at line 52). This directly contradicts the documented rule that `environment.load_project_environment()` is the only dotenv loader and that only executable entry points call it. Because F1 makes every import load the whole tree, **any import of any module in this package mutates the process environment from a `.env` file on disk** — silently overriding a library caller that manages `os.environ` itself, which the README explicitly says is supported.
2. **Un-namespaced environment variables.** `TIER2_*`, `FUSION_*`, `DUP_COSINE_THRESHOLD`, `LLM_MODEL`, `LLM_API_KEY` occupy generic names in the process environment and will collide with any co-deployed application.

### 3.5 Duplicated helpers (missing shared kernel)

| Helper | Copies | What it signals |
|---|---:|---|
| `main()` | 36 | No CLI framework |
| `build_arg_parser()` / `build_parser()` | 26 | No CLI framework |
| `_copy_errors()` | 5 | No shared graph-node base |
| `_json_default()` | 5 | No shared serialization |
| `_model_dump()` | 4 | No shared serialization (`cli.py` and `api.py` copies are byte-identical) |
| `_number()`, `_iso_date()`, `_first_column()`, `_parse_date()` | 12 combined | No shared coercion primitives |
| `utc_now()` | 3 | No shared time primitive |

---

## 4. Current architectural strengths

These are the parts that are *right*, and the restructure must preserve every one of them.

| # | Strength | Where | Why it matters |
|---|---|---|---|
| **S1** | **Reproducibility spine.** Versioned manifests, canonical scoring payload, content digests, component hashes, evidence digests, and a zero-provider-call replay path that verifies the expected digest. | `orchestration/run_manifest.py` (533 LOC), `live_runner.py:1344-1370` | This is the system's core product guarantee. It is unusually well built and is the reason a restructure is even safe to attempt. |
| **S2** | **Presentation/scoring separation is contract-tested, not merely conventional.** | `tests/test_report_golden.py::test_presentation_does_not_alter_scores_or_state` asserts that building a view leaves `canonical_scoring_payload` and the full manifest bundle byte-identical. | A real executable invariant. It converts a policy into a gate. |
| **S3** | **Canonical store design.** Portable SQLAlchemy types (`UTCDateTime`, `JSON`/`JSONB` variant), `ProvenanceMixin` on every normalised record, repositories separated from models, Alembic migrations, PID-safe engine with SQLite pragmas. | `data/store/base.py`, `engine.py`, `models/`, `repositories/`, `migrations/` | Already satisfies the documented PostgreSQL migration path with no agent or coordinator signature change. |
| **S4** | **One provider status vocabulary with a stated rationale.** `provided \| loaded \| empty \| stale \| skipped \| error`, with "a missing item is a status, not an exception" enforced in `ItemStatus.__post_init__`. | `data/providers/base.py` | The correct fail-closed primitive, and market-neutral by deliberate design. |
| **S5** | **Coverage/coordinator contract.** `ensure_coverage(symbols, as_of, horizon, requirements, refresh)` returning a typed report with per-item status, provider-call counts, cache hits, and quality flags; a warm cache returns zero provider calls. | `data/ingestion/{coverage,india_coordinator}.py` | The cleanest expression of the cache-first invariant anywhere in the tree. Generalises directly to a second market. |
| **S6** | **The adapter seam.** Canonical rows are projected into the market-neutral contracts the agents already consume, rather than agents learning about India. | `data/adapters/` (5 modules) | The right idea, and the mechanism by which a US track can be added without touching analysis. |
| **S7** | **Path resolution independent of the shell.** `paths.py` resolves from `INVESTMENT_RESEARCH_ROOT` or the installed source location; no hard-coded directory literal remains anywhere in `src/` (verified). | `paths.py` | Enables arbitrary-cwd execution, which is covered by tests. |
| **S8** | **Native-runtime containment with a documented cause.** Thread caps applied before scientific imports; API reports run in `spawn` worker processes. | `native_runtime.py`, `api.py:162-205` | Solves a real macOS OpenMP abort. Must survive verbatim. |
| **S9** | **Observability is explicitly excluded from scoring.** `metrics.py` documents that metric *values* never enter the canonical payload; only stable shape is exposed. | `orchestration/metrics.py:1-14` | Prevents observability from breaking replay determinism — a subtle trap avoided. |
| **S10** | **Per-ticker failure isolation in every node**, with diagnostics and errors accumulated rather than raised. | all six `orchestration/nodes/*.py` | A missing article never aborts a valid ticker. |
| **S11** | **Model promotion is governed separately from training.** Runtime safety policy (`config/model_safety.json`) is independent of the feature-column contract; US artifacts are quarantined; India is conditional with a freshness ceiling; deterministic scores are the fallback. | `data/model_integrity.py`, `config/model_safety.json` | Training success does not promote a model. This discipline is rare and valuable. |
| **S12** | **Test suite is contract-oriented, not mock-bound.** 707 test functions; only ~7 import private symbols and only **12 of 131 patch calls use string module paths** (the kind that break on a move). | `tests/` | Materially lowers restructure risk — see §13. |

---

## 5. Current architectural weaknesses

Ordered by architectural consequence, not by size.

### W1 — No import-time modularity (root cause of several others)

`__init__.py` eagerly importing the pipeline means the package cannot be partially loaded. Consequences: Alembic migrations import the report engine; the ingestion CLI pays the full scientific-stack import; `agents/fundamental/llm_provider`'s dotenv side effect fires on every import; and the "agents never import providers" rule is unverifiable because everything is loaded regardless.

### W2 — `live_runner.py` conflates six responsibilities

| Responsibility inside `live_runner.py` | Belongs in |
|---|---|
| Composition root / dependency assembly | `pipeline/` |
| Reference data: `DEFAULT_US_TICKERS`, `DEFAULT_INDIA_TICKERS`, `INDIA_NIFTY_BANK_TICKERS`, `INDIA_NIFTY_IT_TICKERS`, `COMPANY_NAME_OVERRIDES` (lines 91-227) | `data/reference/` |
| Path/DB defaults: `DEFAULT_DB_PATH`, `DEFAULT_OWNERSHIP_DB_PATH`, `DEFAULT_REPORT_DIR`, model-panel paths (lines 71-90) | `platform/settings/` |
| Ticker-catalog query service (`available_us_tickers`, `available_india_tickers`, `available_market_tickers`) consumed by the HTTP API | `data/reference/` + `interfaces/http/` |
| Model-feature resolution + safety gating (lines 805-1118) | `analysis/fundamental/` |
| Ownership **refresh** — a network write path (`refresh_india_ownership_data`, lines 1228-1307) | `data/ingestion/` |
| Report/PDF artifact writing (lines 1124-1175) | `pipeline/` |

`run_live_pipeline()` accepts **31 keyword arguments** because there is no run-configuration object.

### W3 — `StockOrchestratorState` is a bag, not a contract

60 fields on a `TypedDict(total=False)`, largely `Any`. It mixes four incompatible categories:

- **Identity/inputs:** `run_id`, `as_of_date`, `market`, `tickers`, snapshots, price frames.
- **Injected service instances:** `ingestion_feeder`, `sentiment_processor`, `regime_engine`, `combiner_engine`, `combiner_explanation_client`, `label_policy_store`, `news_store`. Dependency injection through the state object means nodes are not pure transforms and the state is not serialisable.
- **Replay overrides:** `precomputed_*`, `replay_*` (7 fields).
- **Presentation flags and artifact paths:** `report_audience`, `enable_capital_returns`, `enable_valuation`, `enable_phase8_analysis`, `report_path`, `report_pdf_path`.

The last group is why presentation concerns leak into the scored state at all.

### W4 — `datasetBuilder.py` is a 4,321-line multi-responsibility monolith on the runtime import path

| Contents | Lines | Actual responsibility |
|---|---:|---|
| Universe constants (`US_TICKERS`, `IN_TICKERS`, CIK fallback, sector-ETF maps, FRED series map) | ~200 | Reference data |
| `AlphaVantageClient` | 377 | Provider |
| `PriceLoader` | 283 | Provider |
| `SECFundamentalLoader` | 1,167 | **The entire US fundamental provider** |
| `build_alpha_factors`, `build_pit_fundamental_features`, `add_sector_relative_features` | ~250 | Feature engineering |
| `build_labels`, `build_fixed_benchmark_labels`, `add_label_variants` | ~120 | ML label construction |
| `add_regime_features`, `build_regime_feature_frame` | ~120 | Regime features (parallel to `orchestration/regime/feature_builder.py`) |
| `build_dataset`, `build_india_bhavcopy_dataset`, checkpointing | ~800 | Dataset assembly |
| `train_lambdamart` | ~136 | **Training — duplicating `models/fundamental/train_lambdamart.py`** |
| `main()` + arg validation | ~300 | CLI |

It is imported by **12 source modules**, including `live_runner.py` (deferred, twice), `peer_universe.py`, both live feature builders, `news/aliases.py`, and `models/fundamental/phase_feature_contracts.py`. The camelCase filename is the only file in the tree that breaks the naming convention — a trivial issue next to the coupling.

### W5 — Reporting performs I/O

`orchestration/reports/` is a presentation layer that reads the database and constructs network providers:

- `report_evidence.py:11-13` → `data.adapters.india_price_history`, `data.store.repositories.company`, `data.store.repositories.market`
- `pdf_report.py:415-417` → constructs `MarketDataService()` (a network-capable provider) during rendering
- `news_digest.py:119,157` → `data.news.store`

A renderer that can make a network call cannot be a deterministic function of the scored state.

### W6 — Scoring imports an output formatter

`orchestration/combiner/rules.py:17` imports `assign_label` from `output/fundamental/ranked_view.py`. The label vocabulary — a scoring policy governed by `label-stability-v1` and constrained by the release policy — lives in a 51-line "output formatter" package whose other function (`build_ranked_rows`) has no production consumer.

`combiner/confidence.py:9-13` similarly reaches into `data/fundamental/interim_overlay.py` for three constants (`BASIS_ANNUAL`, `BASIS_INTERIM`, `INTERIM_BASIS_CONFIDENCE_FACTOR`) — domain vocabulary and a policy factor that happen to live in a data-access module.

### W7 — Four parallel provider abstractions, and market-specific code inside analysis

Beyond F4: `agents/fundamental/live_india_feature_builder.py` is a **market-specific module inside the analysis layer** that imports `MarketDataService` directly, bypassing the canonical `PriceRepository`. The stated architectural rule ("keep market-specific normalisation in the adapters so the agents stay market-neutral") is violated by the single most India-specific file in `agents/`.

### W8 — Configuration is not a layer

See §3.4. Two typed settings objects exist (both from the India ingestion work); the other 70 environment reads are inline, scattered, partially un-namespaced, and one of them mutates the environment at import.

### W9 — `config/fundamental.py` is scoring policy, not configuration

`DIMENSION_WEIGHTS`, `DIMENSION_METRICS`, `LOWER_IS_BETTER_METRICS`, `DISPLAY_ONLY_METRICS`, `RANK_LABELS`, `MARKET_BENCHMARKS`, and the eligibility thresholds are **analytical policy that changes the published score**. They sit in a package named `config` next to deployment settings, so they are not covered by the version-bump discipline that governs `combiner-v3` / `fundamental-rank-v3`.

### W10 — Three repo-root/source-package name collisions

`config/` ↔ `src/investment_research/config/`; `data/` ↔ `src/investment_research/data/`; `output/` ↔ `src/investment_research/output/`. In all three cases the two things are unrelated (policy files vs typed settings; datasets vs 30k LOC of code; release PDFs vs a table formatter).

### W11 — No enforcement of any documented layering rule

No import-boundary test, no linter, no formatter, no type checker configured. `pyproject.toml` has no `[tool.ruff]`, `[tool.mypy]`, or equivalent. Every rule in `CLAUDE.md`, the README's "Development rules", and `US_Track_And_Chart_Agent_Guide.md` §2 is a convention enforced by human review only.

### W12 — Generated and mutable artifacts committed to Git

| Path | Problem |
|---|---|
| `src/stockstart_investment_research.egg-info/` | Build artifact in version control, and **stale**: it is missing `investment-research-india-data`, `investment-research-india-provider`, `investment-research-india-ops`, and `pyarrow` relative to `pyproject.toml`. |
| `runtime/decision_history.sqlite` | **Authoritative published-label hysteresis state**, committed as a binary and re-committed across 4 commits. Any two developers running reports produce conflicting binaries. |
| `runtime/manifests/*.json` (7 files) | Valuable replay evidence, but stored in a directory that routine runs write into — so ordinary use dirties `git status`. |
| `output/pdf/phase8_release_acceptance_2026-08-13.pdf` | A binary release artifact in a directory that collides with a source package name. |
| `runtime/Par Yield.csv`, `runtime/imports/bis_india_policy_rate_daily.csv` | **Referenced by no code.** Operator-supplied source data parked in a runtime (ephemeral) directory; the filename contains a space. |
| `.DS_Store`, `runtime/.DS_Store` | macOS noise, tracked. `.gitignore` does not exclude them. |

### W13 — `tests/fixtures/` conflates fixtures with release evidence

Of 13 JSON files, **2 are true test fixtures** (`golden_india_long_term_view.json`, `phase0_baseline.json`, both read by `test_report_golden.py`). The other **11 `phase*_2026-08-13.json` files are dated release-evidence records written by `scripts/validate_*` and read by no test**. They are records of an audit, not inputs to one.

### W14 — Two live screener API generations, one with no client

`/api/india/screener*` (legacy, queried by `data/market_screener.py` with hand-written `select()` statements that bypass the repository layer) and `/api/screener*` (newer, via `ScreenerRepository`). The UI uses only the legacy set. `market_screener.py` reading `data/store/models` directly is itself a repository-boundary violation.

### W15 — LangGraph is a required dependency that provides nothing the fallback does not

The graph is strictly linear with no conditional edges, no fan-out, no checkpointing, and no interrupts. `_SimpleCompiledGraph` is behaviourally identical. LangGraph sits in `[project.dependencies]` (required), not in an optional extra, while the code treats it as optional. This is minor today but becomes material when the documented horizon-conditional routing arrives — at which point the two paths must be kept equivalent by hand.

---

## 6. Architectural debt inventory

Each item carries a severity, the evidence, and the phase that clears it.

| ID | Debt | Severity | Evidence | Cleared in |
|---|---|---|---|---|
| D01 | Eager package `__init__` collapses all modularity | **Critical** | closure 159 vs 2 | Phase 1 |
| D02 | No import-boundary enforcement | **Critical** | no such test; W11 | Phase 1 |
| D03 | `live_runner.py` god-module (6 responsibilities, 31 kwargs) | **High** | 1,733 LOC | Phase 7 |
| D04 | Three inverted imports into `live_runner` | **High** | `peer_universe:540`, `scheduler:270`, `aliases:383` | Phase 3 |
| D05 | `datasetBuilder.py` monolith on the runtime path | **High** | 4,321 LOC, 12 importers | Phase 6 |
| D06 | Four canonical-store bypasses | **High** | `live_india_feature_builder:30`, `pdf_report:415`, `live_runner:1253`, `live_runner:748-795` | Phase 5 |
| D07 | Four parallel provider abstractions | **High** | §1.2 F4 | Phase 5 |
| D08 | Reporting performs I/O | **High** | `report_evidence:11-13`, `pdf_report:415`, `news_digest:119` | Phase 7 |
| D09 | Scoring imports an output formatter | **Medium** | `combiner/rules.py:17` | Phase 4 |
| D10 | Schema types scattered across 8 modules in 5 packages | **Medium** | see §12 | Phase 2 |
| D11 | 72 scattered env reads; 1 import-time env mutation | **Medium** | `llm_provider.py:52-56` | Phase 4 |
| D12 | Scoring policy stored in `config/fundamental.py` | **Medium** | W9 | Phase 4 |
| D13 | `xmaf/` vestigial second architecture | **Medium** | §7.1 | Phase 6 |
| D14 | 5 zero-byte "implemented" modules documented as importable | **Medium** | §7.2 | Phase 6 |
| D15 | Superseded `parsers/` and `classifiers/` subpackages | **Medium** | §7.3 | Phase 6 |
| D16 | 36 `main()` / 26 arg-parsers with no shared CLI scaffolding | **Medium** | §3.5 | Phase 8 |
| D17 | `api.py` monolith, no routers/service layer | **Medium** | 444 LOC, 11 routes, 3 domains | Phase 8 |
| D18 | Two screener generations; repository bypass | **Medium** | W14 | Phase 8 |
| D19 | Generated/mutable artifacts committed | **Medium** | W12 | Phase 0 |
| D20 | Release evidence stored as test fixtures | **Low** | W13 | Phase 0 |
| D21 | Repo-root vs source-package name collisions | **Low** | W10 | Phase 9 |
| D22 | Offline research code inside `data/` and `models/` on the runtime path | **Medium** | ~10k LOC of `check_*`/`build_*`/`evaluate_*` in `data/fundamental/` | Phase 6 |
| D23 | Duplicated helpers (`_model_dump`×4, `_copy_errors`×5, `utc_now`×3, …) | **Low** | §3.5 | Phases 2, 4, 8 |
| D24 | LangGraph required-but-optional | **Low** | W15 | Phase 7 |
| D25 | No linter, formatter, or type checker configured | **Medium** | `pyproject.toml` | Phase 1 |
| D26 | Stale committed `egg-info` diverged from `pyproject.toml` | **Low** | 3 missing scripts, missing `pyarrow` | Phase 0 |
| D27 | `CLAUDE.md` is untracked | **Low** | `git status` | Phase 0 |
| D28 | Documentation asserts a TFT/GNN engine exists | **Low** | README §"X-MAF sentiment pipeline"; `CLAUDE.md`; files are 0 bytes | Phase 0 |

---

## 7. Legacy / transitional subsystem analysis

### 7.1 `xmaf/` — an absorbed project with a complete second architecture

`xmaf/` (7,564 LOC) contains **two genuinely production-critical subsystems and one vestigial parallel stack**.

**Production-critical (must survive, must be renamed and relocated):**

| Path | Role | Importers |
|---|---|---|
| `xmaf/connectors/schemas.py` | `IngestedSignal`, `IngestionRequest`, `ContentType` — **the second-most-depended-upon module in the repo** | 35 |
| `xmaf/connectors/feeders/{base,alpaca,exa,fmp,reddit,yfinance}.py` | The evidence acquisition layer | 8 on `base` |
| `xmaf/connectors/aggregator.py` | `UnifiedDataFeeder` — dedup, ordering, per-source status | 4 |
| `xmaf/state_machine/nodes/sentiment_node/**` (cascade, fusion, narrative, transcripts, config, engine, schemas, prompts) | The entire sentiment cascade | production graph node |

**Vestigial parallel stack (dead — zero importers anywhere including tests):**

| Path | Evidence |
|---|---|
| `xmaf/state_machine/graph.py` | A **second LangGraph** with one live node and three `_stub_node` placeholders for technical/backtesting/output. No importer. |
| `xmaf/state_machine/state.py` | A **second `GraphState`** with keys for `technical_analysis_report`, `fundamental_analysis_report`, `arbitrated_decision` — none produced. Imported only by the dead `graph.py`. |
| `xmaf/main.py` | A **second CLI entry point** ("X-MAF trial-run entrypoint"). No importer, not a console script. Its only consumer of `config/xmaf/logging.conf`. |
| `xmaf/output_layer/report_generator.py` | A **second report generator** — 0 bytes. |
| `xmaf/computational_engines/{indicators,tft_gnn_model}.py` | 0 bytes each. |
| `xmaf/connectors/{alternative_scraper,macro_connectors}.py` | 0 bytes each. |
| `config/xmaf/{settings,agents_config}.yaml` | 0 bytes each. |

**Partially live:** `xmaf/backtesting/{weight_engine,post_trade_audit}.py` (251 LOC) — no source importer, but exercised by `tests/xmaf/test_agents.py:54-55`. `docs/MVP_Full_Architecture_Plan.md` §7 designates them as the sentiment-component audit inside a future backtest harness. **Do not delete.**

### 7.2 Documentation asserts capabilities that do not exist

Both the README ("The X-MAF computational-engine and backtesting packages remain importable, but the unified graph does not currently call the experimental TFT/GNN engine") and `CLAUDE.md` ("`xmaf/computational_engines/` (TFT/GNN) … importable but unused") imply a TFT/GNN engine exists. `tft_gnn_model.py` is **0 bytes**. `docs/strategy_scoring_trending_and_agents.md:235` is the only document that states this correctly: *"`xmaf/computational_engines/indicators.py` is an empty stub; ignore it."*

### 7.3 Superseded generations inside the sentiment node

The code documents its own supersession. `transcripts/deception_lexicon.py` header: *"Porting notes from `parsers/deception_rules.py` — The original `CorporateDeceptionParser` used 11 unweighted regex patterns … This module generalises that approach."*

| Superseded | Successor | Importers of the superseded |
|---|---|---|
| `sentiment_node/parsers/deception_rules.py` (55 LOC) | `sentiment_node/transcripts/deception_lexicon.py` (292 LOC) | 0 |
| `sentiment_node/parsers/transcript_parser.py` (48 LOC) | `sentiment_node/transcripts/segmenter.py` (487 LOC) | 0 |
| `sentiment_node/classifiers/fast_triage.py` (84 LOC) | `sentiment_node/cascade/tier1_finbert.py` (396 LOC) | 0 |
| `sentiment_node/classifiers/deep_inference.py` (131 LOC) | `sentiment_node/cascade/tier2_llm.py` (588 LOC) | 0 |

### 7.4 Compatibility shims

| Shim | Content | Consumers |
|---|---|---|
| `agents/fundamental/pipeline.py` (7 LOC) | *"Backward-compatible import path for the fundamental agent runner"* | `tests/test_output.py`, `tests/test_fundamental_agent.py` |
| `orchestration/regime/macro_fetcher.py` (24 LOC) | *"Compatibility wrappers … The production cached implementation lives in `data.fundamental.market_data`"* | `tests/test_regime_macro_fetcher.py` only |
| `--cache-only` CLI flag | *"Deprecated explicit spelling of the default behavior"* | documented in README |

### 7.5 Two India price pipelines that are chained, not parallel

An earlier reading suggests duplication; the evidence shows a chain:

```text
india_pipeline.py (data/ingestion, checkpointed, 9 stages)
   ├─ imports data/fundamental/download_india_nse_data.py   (raw NSE archive download)
   ├─ imports data/fundamental/build_india_price_store.py   (raw → parquet, resumable)
   └─ imports data/ingestion/bhavcopy_importer.py           (parquet → canonical SQL)
```

**Therefore `download_india_nse_data.py` and `build_india_price_store.py` are runtime-critical ingestion components mis-located in `data/fundamental/`** — not offline dataset tools. `prepare_india_bhavcopy_stores.py` and `india_bhavcopy_stores.py` serve the *training-panel* branch (parquet → `datasetBuilder`), which remains a genuinely separate consumer of the same normalised parquet.

The residual risk is real but narrower than "two pipelines": **the training panel and the runtime store are derived from separately-maintained normalisations of the same bhavcopy source.** `agents/fundamental/lambdamart_parity_harness.py` exists to detect divergence and must be retained and wired into CI.

### 7.6 Documentation status classification

| Document | Date | Status | Treat as |
|---|---|---|---|
| `README.md` | 2026-08-13 | Current handbook | **Authoritative** (except the TFT/GNN claim, §7.2) |
| `docs/long_term_report_release_policy.md` | 2026-08-13 | Current | **Authoritative** for permitted claims and frozen contracts |
| `docs/India_Data_Ingestion_Operations_Runbook.md` | — | Current | **Authoritative** for operations |
| `CLAUDE.md` | untracked | Current | Authoritative for agent guidance; **not in version control** |
| `docs/implementation_plan_long_term_report.md` | — | Phases 0–8 complete | Implementation history |
| `docs/India_Data_Ingestion_Layer_Implementation_Plan.md` | 2026-08-10 | Implemented; §17 records a completion assessment | Implementation history + **binding design intent** (§8 layout, §16 Postgres trigger) |
| `docs/India_Data_Ingestion_Critical_Gap_Audit.md` | 2026-08-11 (+2026-08-12 remediation note) | **Four §4.2 bypasses verified still open** | Live defect list |
| `docs/report_quality_review_2026-08-12.md` | 2026-08-12 | Defects fixed per the 08-13 assessment | Superseded history |
| `docs/improvement_assessment_2026-08-13.md` | 2026-08-13 | **Two functional defects open** (§5.1 valuation method-eligibility gate; §5.2 implausible-metric direction text) | Live defect list — *functional, out of restructure scope* |
| `docs/strategy_scoring_trending_and_agents.md` | 2026-08-13 | Roadmap | **Binding future direction** (§4.2 architectural rules) |
| `docs/MVP_Full_Architecture_Plan.md` | 2026-08-08 | *"Proposal — no implementation started"*; its §4 data layer was **superseded** by the delivered `data/store` design | Future direction for agents/graph/backtesting only |
| `docs/US_Track_And_Chart_Agent_Guide.md` | 2026-08-08 | *"Proposal — no implementation started"* | **Binding layering contract** (§2.1) + future US/chart direction |
| `docs/Exa_News_And_Quant_Data_Plan.md` | 2026-07-22 | *"no implementation started"* — but **partially delivered** (news store, budget ledger, alias store, query planner, domain policy all exist) | Partially superseded |
| `docs/Factor_Coverage_And_Web_Search_Proposal.md` | 2026-07-20 | *"no implementation started"* — but **partially delivered** (ownership layer exists) | Partially superseded |

---

## 8. Canonical execution and data paths

### 8.1 Canonical execution path (report generation)

```text
CLI (cli.py) ─┐
FastAPI worker ├─► run_live_pipeline()  [orchestration/live_runner.py:1308]
Library call ─┘        │
   ├─ replay branch: load_manifest → state_from_manifest → build_graph().invoke
   │                → verify content_digest(canonical_scoring_payload) == expected
   │                → zero provider calls (hard requirement)
   └─ live branch:
        1. prepare_india_coverage()          → IndiaIngestionCoordinator.ensure_coverage
        2. load_fundamental_snapshots()      → IndiaFundamentalAdapter | SnapshotStore | FMP
        3. load_regime_market_data()         → IndiaRegimeAdapter, else MarketDataService  ⚠ bypass
        4. resolve_model_feature_frame()     → live builders / prepared panel
                                             → assess_runtime_model_frame (safety gate)
        5. load_ownership_overlays()         → OwnershipStore (+ NseOwnershipFetcher write) ⚠ bypass
        6. build_graph().invoke(state)
             fundamental → ingestion → regime → sentiment → combiner → report
        7. build_retail_report_view()        → typed view
        8. render_pdf_report() / markdown    ⚠ constructs MarketDataService during render
        9. build_manifest() + save_manifest()
       10. finalize_run_metrics()
```

**Canonical:** steps 1, 2, 4, 6, 7, 9, 10 and the entire replay branch.
**Transitional:** steps 3, 5, 8 (marked ⚠) — each is a documented bypass of the canonical store.

### 8.2 Canonical data path (India, runtime)

```text
IndianAPI / NSE UDiFF / RBI-DBIE / yfinance gap-fill
   → data/providers/india/*            (raw capture, budget, retries, usage accounting)
   → data/providers/india/parsers/*    (pure parsers)
   → data/ingestion/india_coordinator  (coverage policy, watermarks, leases, quality)
   → data/store/repositories/*         (idempotent upserts, provenance, lineage)
   → runtime/cache/india_ingestion.sqlite
   → data/adapters/india_*             (projection into market-neutral contracts)
   → agents / regime / sentiment / ownership / reports
```

This is the correct, canonical path and matches `docs/India_Data_Ingestion_Layer_Implementation_Plan.md` §4 and §8.

### 8.3 Canonical data path (offline training panel)

```text
NSE archives
   → data/fundamental/download_india_nse_data.py     (raw files)
   → data/fundamental/build_india_price_store.py     (raw → parquet, resumable)
   → data/fundamental/india_bhavcopy_stores.py       (parquet readers)
   → data/fundamental/datasetBuilder.build_india_bhavcopy_dataset
   → data/datasets/india/lambdamart/v3_bhavcopy/…
   → models/fundamental/train_*                       (walk-forward, final bundle)
   → artifacts/models/india/fundamental/…
   → data/model_integrity.assess_runtime_model_frame  (promotion gate)
```

Canonical for training. Its first two stages are *shared with §8.2* (the SQL import branch consumes the same parquet), which is why they must be relocated to the ingestion layer rather than to `research/`.

### 8.4 Legacy / transitional paths

| Path | Status |
|---|---|
| `MarketDataService` parquet cache under `runtime/cache/market_data/` | Transitional — Gen 1; still the fallback for regime, the source for PDF charts, and the price source for India live model features |
| `NseOwnershipFetcher` → `ownership_live.sqlite` | Transitional — parallel to the canonical ownership evidence |
| `/api/india/screener*` + `data/market_screener.py` | Legacy generation; still the only one the UI uses |
| `xmaf/state_machine/graph.py`, `state.py`, `main.py`, `output_layer/` | Dead |
| `sentiment_node/parsers/`, `sentiment_node/classifiers/` | Dead (superseded) |
| `agents/fundamental/pipeline.py`, `orchestration/regime/macro_fetcher.py` | Shims, test-only consumers |
| `orchestration/demo_runner.py` | Dead — no importer, not a console script |
| `datasetBuilder.train_lambdamart` | Duplicate of `models/fundamental/train_lambdamart.py` |

---

## 9. Target architecture

### 9.1 The organising principle

**Boundaries are drawn by allowed side effects, not by subject matter.**

Every invariant this system defends is an assertion about effects: *cache-first* (no network unless asked), *point-in-time* (no reads past the decision date), *fail-closed* (no fabricated values), *replay determinism* (no I/O, no clock, no randomness), *presentation ≠ scoring* (rendering has no write-back). Subject-matter grouping ("fundamental things here, India things there") cannot express any of those. Effect grouping can, and it turns each invariant into a checkable import rule.

Secondary principle: **the market axis is confined to three layers.** Market-specific code may exist only in acquisition, projection, and reference. Analysis, scoring, reporting, and pipeline are market-neutral. This is the existing stated intent, made structural.

### 9.2 The nine boundaries

---

#### B1 — `platform/` — Runtime kernel

- **Responsibility:** filesystem layout, environment loading, typed settings, native-thread containment, time primitives, deterministic serialization, CLI scaffolding.
- **Owns:** `paths.py`, `environment.py`, `native_runtime.py`, `settings/*`, `time.py`, `serialization.py`, `cli_support.py`.
- **May depend on:** the standard library only.
- **Must not depend on:** anything else in the package. No domain concept may appear here.
- **Why it exists:** 37 modules already import `paths`. Making the kernel explicit and dependency-free is what allows every other boundary to be imported in isolation.
- **Future change it isolates:** deployment topology (container paths, mounted dotenv, Postgres DSN, thread policy) changes here and nowhere else.

---

#### B2 — `contracts/` — Domain types and policy versions

- **Responsibility:** every type that crosses a boundary, plus every schema/policy version constant.
- **Owns:** market/horizon vocabulary, `FundamentalSnapshot`, `FundamentalAgentOutput`, `IngestedSignal`, `IngestionRequest`, `SentimentAlphaFactor`, `RegimeFeatures`, `RegimeNodeOutput`, ownership schemas and overlays, `ScoreContribution`, `ConfidenceAssessment`, `CombinedRecommendation`, `ItemStatus`/`FetchStatus`/coverage report, and `versions.py`.
- **May depend on:** `platform/` only.
- **Must not depend on:** anything that performs I/O. **Zero network, zero database, zero filesystem.**
- **Why it exists:** contract types are today spread across 8 modules in 5 packages, and `run_manifest.py` — the reproducibility spine — must import from all of them. Concentrating them makes replay compatibility a property of one package. Concentrating the *version constants* makes the version-bump rule mechanically checkable.
- **Future change it isolates:** manifest schema evolution, a second horizon's score contract (`long_term_score` / `short_term_score` as separate fields, per `strategy_scoring_trending_and_agents.md` §4.2), a second market's status vocabulary.

---

#### B3 — `data/` — Persistence and all network I/O

The only layer permitted to touch a database or a network socket. Subdivided by effect:

| Sub-boundary | Responsibility | May depend on | Must not depend on |
|---|---|---|---|
| `data/store/` | Canonical relational store: models, repositories, records, engine, migrations | `platform/`, `contracts/` | acquisition, ingestion, projection, anything above `data/` |
| `data/acquisition/` | **All** network I/O. One provider protocol; market and domain subpackages; news/social/transcript feeders | `platform/`, `contracts/`, `data/store/` (write) | ingestion, projection, analysis, scoring, reporting, pipeline |
| `data/ingestion/` | Coverage policy, watermarks, budgets, leases, quality audits, bootstrap pipelines, scheduling, backup/retention | `platform/`, `contracts/`, `data/store/`, `data/acquisition/`, `data/reference/` | analysis, scoring, reporting, pipeline |
| `data/projection/` | Canonical rows → `contracts/` types. Per market | `platform/`, `contracts/`, `data/store/` | acquisition, ingestion, analysis, scoring, reporting |
| `data/reference/` | Universes, taxonomies, sector maps, benchmark maps, company aliases, name overrides, CIK fallbacks | `platform/`, `contracts/` | everything else in `data/` |
| `data/snapshots/`, `data/evidence/`, `data/ownership/`, `data/imports/` | Gen-1 domain stores retained during consolidation, each with a recorded consolidation verdict | `platform/`, `contracts/`, `data/acquisition/` | analysis, scoring, reporting, pipeline |

- **Why `data/reference/` is new and load-bearing:** it simultaneously removes all three inverted imports into `live_runner` (`peer_universe` needs `US_TICKERS`, `news/aliases` needs `COMPANY_NAME_OVERRIDES`, `scheduler` needs `DEFAULT_DB_PATH`), removes `live_runner`'s two deferred imports of `datasetBuilder` (also for `US_TICKERS`), and gives the second market an obvious place to declare its universe. It is the highest-leverage single boundary in this plan after B1.
- **Why `acquisition` is one boundary and not four:** F4. A single provider protocol is the precondition for the documented US track, and `data/providers/base.py` already contains the right contract — it just isn't the only one.
- **Future change it isolates:** SQLite → PostgreSQL (`docs/India_Data_Ingestion_Layer_Implementation_Plan.md` §16), provider swaps, new markets, new evidence sources.

---

#### B4 — `analysis/` — Bounded analytical engines

- **Responsibility:** transform `contracts/` inputs into `contracts/` outputs. Fundamental factor/rank/model scoring, regime classification, sentiment cascade, ownership signals, capital returns, valuation, long-term narrative, LLM narration clients.
- **May depend on:** `platform/`, `contracts/`.
- **Must not depend on:** `data/` (any sub-boundary), `scoring/`, `reporting/`, `pipeline/`, `interfaces/`, `research/`.
- **Why it exists:** this is where the "agents never import providers" rule from `US_Track_And_Chart_Agent_Guide.md` §2.1 becomes structurally true rather than aspirational. It is also where the four documented future agents (chart, macro, risk, portfolio) land without touching anything else.
- **Note on the display-only engines:** `capital_returns`, `valuation`, `long_term` move here from `reports/`. They compute NOPAT, ROIC, WACC bands, and reverse-DCF — that is analysis by any definition, and burying it in a rendering package makes the "display-only" property depend on a directory name. Under B5's rule (`scoring/` imports `contracts/` only), scoring **structurally cannot** import them, which is a stronger guarantee than the current convention. See §13-H4.
- **Future change it isolates:** new agents, new analytical methods, per-market feature builders becoming market-neutral.

---

#### B5 — `scoring/` — Versioned deterministic composition

- **Responsibility:** combine bounded component signals into the published score, label, and confidence. Horizon policy. Label vocabulary and thresholds. Label-stability hysteresis. Dimension weights and metric definitions.
- **May depend on:** `platform/`, `contracts/`. **Nothing else.**
- **Must not depend on:** `analysis/`, `data/`, `reporting/`, `pipeline/`.
- **Why it exists as its own boundary rather than inside `pipeline/`:** the combiner is governed by `combiner-v3`, `fundamental-rank-v3`, `confidence-v2`, `label-stability-v1` — public, frozen, release-policy-listed contracts whose change cadence is measured in months and requires promotion evidence. The graph is execution plumbing whose change cadence is measured in days. They change for different reasons, under different approval, and must not share a package. The `contracts/`-only dependency rule is also what makes the "presentation ≠ scoring" and "display-only stays display-only" invariants mechanically enforceable.
- **Future change it isolates:** per-horizon score contracts (`strategy_scoring_trending_and_agents.md` §4.2 rule 1: *"Do not overload `combined_score`"*), the horizon weight matrix, new score policy versions.

---

#### B6 — `reporting/` — Presentation

- **Responsibility:** typed view models, audience shaping, terminology, health bands, evidence ledgers, news digests, Markdown and PDF rendering.
- **May depend on:** `platform/`, `contracts/`.
- **Must not depend on:** `data/`, `analysis/`, `scoring/`, `pipeline/`. **No I/O of any kind** — no database read, no provider construction, no network.
- **Why it exists:** W5. A renderer that can call a provider mid-render is not a deterministic function of the scored state, which undermines both replay and the golden-view contract. Making reporting I/O-free is the enforcement.
- **Consequence:** evidence currently gathered inside `report_evidence.py` and `news_digest.py` must be gathered by `pipeline/` and passed in. This is a mechanical move, not a semantic change.
- **Future change it isolates:** new audiences, new output formats, UI-driven view changes, the documented technical/risk report sections.

---

#### B7 — `pipeline/` — Execution topology and composition root

- **Responsibility:** the state contract, the graph, the node wrappers, run assembly (the composition root), manifest build/load/replay, and run metrics.
- **May depend on:** everything below it (`platform/`, `contracts/`, `data/`, `analysis/`, `scoring/`, `reporting/`).
- **Must not depend on:** `interfaces/`, `research/`.
- **Why it exists:** something must be allowed to know about every layer. Concentrating that permission in one boundary is what lets every *other* boundary forbid it. `live_runner.py` is already this thing — it is simply also five other things.
- **Future change it isolates:** horizon-conditional routing and parallel fan-out (`MVP_Full_Architecture_Plan.md` §6.1), new nodes, the LangGraph-vs-fallback equivalence problem.

---

#### B8 — `interfaces/` — Delivery surfaces

- **Responsibility:** CLI commands, HTTP application and routers, request/response schemas, the spawned report worker, static UI assets.
- **May depend on:** `platform/`, `contracts/`, `pipeline/`, and read-only query services in `data/`.
- **Must not depend on:** `analysis/`, `scoring/`, `reporting/` internals (it consumes `pipeline/` results), `research/`.
- **Why it exists:** today the HTTP API imports `live_runner` for ticker catalogs, reaches into `data.store.repositories` directly, and duplicates `_model_dump` with the CLI. A delivery boundary makes "what is public API" answerable.
- **Future change it isolates:** a hosted multi-user deployment, API versioning, a UI build step, additional CLI commands.

---

#### B9 — `research/` — Offline ML lifecycle

- **Responsibility:** dataset construction, feature panels, training, walk-forward evaluation, model comparison, promotion evidence, coverage diagnostics.
- **May depend on:** `platform/`, `contracts/`, `data/` (read), `analysis/` (for parity harnesses).
- **Must not be depended on by:** `platform/`, `contracts/`, `data/`, `analysis/`, `scoring/`, `reporting/`, `pipeline/`, `interfaces/`. **This is the hard rule** — it is what removes ~10k LOC and the entire training stack from the runtime import closure.
- **Why it exists:** the runtime and research lifecycles have incompatible constraints. Runtime must be deterministic, PIT-safe, cache-first, and cheap to import. Research is exploratory, network-heavy, GPU/XGBoost-heavy, and legitimately non-deterministic. Interleaving them (as `data/fundamental/` and `models/fundamental/` do today) forces the runtime to carry research's weight and lets research's mutability leak toward the scoring path.
- **Future change it isolates:** new model families, new panels, retraining cadence, experiment tooling — none of which should ever be able to change a published report.

### 9.3 The one genuinely unresolved architectural decision

**Should the Gen-1 domain stores (`fundamental_agent_live`, `ownership_live`, `news_live`, `screener_import`, `decision_history`, `tier2_verdicts`) be folded into the canonical SQLAlchemy store, or remain separate?**

| Option | For | Against |
|---|---|---|
| **A — Fold all into the canonical store** | One engine, one migration path, one backup/restore, one provenance model, Postgres-ready in a single step; removes the "which store is authoritative?" question permanently | Large migration touching the label-history DB, which controls published labels; `news_live` is an accumulating archive with a cost ledger whose access pattern differs; risks destabilising release-frozen contracts |
| **B — Keep them separate indefinitely** | Zero migration risk now | Permanently two persistence generations; backup/restore and the Postgres trigger cover only part of the data; the "one canonical source" guarantee stays false |
| **C (chosen) — Structurally separate them now, consolidate on evidence later, per store** | Delivers the boundary benefit immediately at near-zero risk; each store gets a recorded, individually-scheduled consolidation verdict; the Postgres trigger in `India_Data_Ingestion_Layer_Implementation_Plan.md` §16 remains satisfiable per store | Two generations persist for longer |

**Chosen: C.** The restructure's job is to make the boundary explicit and the consolidation decision visible; it is not to migrate authoritative label state under time pressure. Recorded verdicts:

| Store | Verdict | Trigger |
|---|---|---|
| `fundamental_agent_live.sqlite` | **Consolidate** into the canonical store | When India projection covers 100% of snapshot fields and the US track has a store-backed snapshot path |
| `ownership_live.sqlite` | **Consolidate** — this is the fix for gap-audit §4.2 item 3 | Phase 5 |
| `news_live.sqlite` | **Keep separate** | Different access pattern (append-heavy archive + cost ledger); revisit at Postgres cutover |
| `screener_import.sqlite` | **Keep separate** | Operator-supplied, licensed, deliberately quarantined from training panels |
| `tier2_verdicts.sqlite` | **Keep separate** | Pure cache; disposable by definition |
| `decision_history.sqlite` | **Keep separate, but stop committing it** | Authoritative published-label state; consolidation requires product sign-off |
| `runtime/cache/market_data/*.parquet` | **Retire** | When regime, PDF charts, and India live model features all read the canonical `PriceRepository` (Phase 5) |

---

## 10. Target dependency rules

### 10.1 The layer order

```text
 9  research/          (offline; nothing below may import it)
 ─────────────────────────────────────────────────────────────
 8  interfaces/        cli · http · web
 7  pipeline/          state · graph · nodes · assembly · manifest · replay · metrics
 ─────────────────────────────────────────────────────────────
 6  reporting/         view models · terminology · renderers          [no I/O]
 5  scoring/           combiner · rules · horizon · confidence · labels [contracts only]
 4  analysis/          fundamental · regime · sentiment · ownership · capital · valuation · long-term
 ─────────────────────────────────────────────────────────────
 3  data/              store · acquisition · ingestion · projection · reference · domain stores
 2  contracts/         all cross-boundary types + version constants    [no I/O]
 1  platform/          paths · env · settings · time · serialization   [stdlib only]
```

### 10.2 The allow-list (the enforceable rule)

| Layer | May import |
|---|---|
| `platform/` | *(stdlib only)* |
| `contracts/` | `platform` |
| `data/store` | `platform`, `contracts` |
| `data/reference` | `platform`, `contracts` |
| `data/acquisition` | `platform`, `contracts`, `data.store`, `data.reference` |
| `data/projection` | `platform`, `contracts`, `data.store` |
| `data/ingestion` | `platform`, `contracts`, `data.store`, `data.acquisition`, `data.reference` |
| `data/*` (domain stores) | `platform`, `contracts`, `data.acquisition` |
| `analysis/` | `platform`, `contracts` |
| `scoring/` | `platform`, `contracts` |
| `reporting/` | `platform`, `contracts` |
| `pipeline/` | `platform`, `contracts`, `data`, `analysis`, `scoring`, `reporting` |
| `interfaces/` | `platform`, `contracts`, `pipeline`, `data` (read-only query services) |
| `research/` | `platform`, `contracts`, `data`, `analysis` |

### 10.3 Named forbidden dependencies (each currently violated)

| # | Forbidden | Currently violated at |
|---|---|---|
| R1 | `analysis/` → `data/` | `agents/fundamental/live_india_feature_builder.py:30`, `peer_universe.py:128,222,421,498`, `feature_builder`/`model_scorer` → `data.fundamental.schemas` |
| R2 | `analysis/` → `pipeline/` | `agents/fundamental/peer_universe.py:540` |
| R3 | `data/` → `pipeline/` | `data/ingestion/scheduler.py:270`, `data/news/aliases.py:383` |
| R4 | `data/store` → `data/acquisition` | `data/store/repositories/operations.py:17` |
| R5 | `scoring/` → anything but `contracts`/`platform` | `combiner/rules.py:17` (→`output/`), `combiner/confidence.py:9` (→`data/`), `combiner/label_policy.py:16` (→`run_manifest`) |
| R6 | `reporting/` → `data/` | `reports/report_evidence.py:11-13`, `reports/news_digest.py:119,157`, `reports/pdf_report.py:415` |
| R7 | `data/` → `research/` | `data/fundamental/datasetBuilder.py:3231,4285`, `check_india_dataset_readiness.py`, `evaluate_india_dataset.py` |
| R8 | anything → `research/` | R7 plus `models/fundamental/phase_feature_contracts.py:10` (bidirectional today) |
| R9 | Any deferred import used to break a cycle | 40+ internal deferred imports; each must be justified as a genuine lazy-load or removed |
| R10 | Market-specific identifiers outside `data/{acquisition,projection,reference}` | `agents/fundamental/live_india_feature_builder.py`, `live_runner`'s India ticker constants, `reports/report_evidence.py` |

### 10.4 Enforcement mechanism

A single test, `tests/test_architecture_boundaries.py`, parses every module in `src/` with `ast` and asserts:

1. every top-level *and* deferred internal import satisfies §10.2;
2. no module in `research/` is imported by any module outside `research/`;
3. `contracts/` and `reporting/` import no I/O-capable module (`requests`, `sqlalchemy`, `sqlite3`, `yfinance`, `urllib.request`, `open()` for write);
4. `scoring/` imports only `contracts/` and `platform/`;
5. the top-level import closure of `investment_research.platform.paths` is ≤ 5 modules;
6. every deferred internal import appears on an explicit allow-list with a one-line justification.

Rule 6 is what prevents the current failure mode — cycles hidden behind function-local imports — from recurring. The allow-list is checked in, so adding a deferred import is a visible decision.

---

## 11. Target repository tree

```text
StockStarAI/
├── pyproject.toml                 # + [tool.ruff], [tool.mypy]; console scripts point at interfaces/cli
├── alembic.ini                    # script_location → src/investment_research/data/store/migrations
├── main.py                        # unchanged behaviour: load env, start uvicorn
├── README.md
├── CLAUDE.md                      # ← to be tracked
├── .env.example
├── .gitignore                     # + *.egg-info/, .DS_Store, runtime/decision_history.sqlite
│
├── config/                        # non-secret versioned policy FILES (not code)
│   ├── model_safety.json
│   ├── news_domain_policy.json
│   ├── company_aliases.csv
│   └── screener_import_fundamentals_template.csv
│
├── datasets/                      # ← was data/datasets/ (removes the data/ name collision)
│   ├── us/ india/ sentiment/ alternative/ shared/
│   └── README.md
│
├── artifacts/
│   ├── models/{us,india}/…
│   ├── backtests/
│   ├── reports/
│   └── release-evidence/          # ← the 11 dated phase*.json records move here
│       └── 2026-08-13/
│           ├── phase2_india_coverage.json … phase8_release_acceptance.json
│           └── phase8_release_acceptance.pdf   # ← was output/pdf/
│
├── runtime/                       # fully git-ignored except .gitkeep
│   ├── cache/ logs/ reports/ manifests/ checkpoints/ backups/
│   └── decision_history.sqlite    # ← no longer committed
│
├── operator-inputs/               # ← was runtime/Par Yield.csv + runtime/imports/
│   └── README.md                  # documents provenance; referenced via env vars
│
├── ui/
│   ├── index.html  styles.css  app.js  screener.js
│
├── docs/
│   ├── ARCHITECTURE.md                       # ← NEW: the living target description
│   ├── ARCHITECTURE_RESTRUCTURE_MASTER_PLAN.md
│   ├── long_term_report_release_policy.md
│   ├── India_Data_Ingestion_Operations_Runbook.md
│   ├── implementation_plan_long_term_report.md
│   ├── India_Data_Ingestion_Layer_Implementation_Plan.md
│   ├── strategy_scoring_trending_and_agents.md
│   ├── US_Track_And_Chart_Agent_Guide.md
│   ├── MVP_Full_Architecture_Plan.md
│   ├── Exa_News_And_Quant_Data_Plan.md
│   ├── Factor_Coverage_And_Web_Search_Proposal.md
│   └── history/                              # ← point-in-time audits, clearly labelled
│       ├── India_Data_Ingestion_Critical_Gap_Audit.md
│       ├── report_quality_review_2026-08-12.md
│       └── improvement_assessment_2026-08-13.md
│
├── src/investment_research/
│   ├── __init__.py                # ← version + __all__ ONLY. No eager imports.
│   │
│   ├── platform/
│   │   ├── paths.py
│   │   ├── environment.py
│   │   ├── native_runtime.py
│   │   ├── time.py                # utc_now, ensure_utc, as_of boundary helpers
│   │   ├── serialization.py       # jsonable, model_dump, json_default (was ×9)
│   │   ├── cli_support.py         # shared parser + JSON/text output (was ×26)
│   │   └── settings/
│   │       ├── storage.py         ← config/storage.py
│   │       ├── india_provider.py  ← config/india_data.py
│   │       ├── llm.py             ← env reads from both llm_provider.py modules
│   │       ├── sentiment.py       ← env reads from sentiment_node/config.py, tier2_llm.py
│   │       ├── evidence.py        ← EXA/Alpaca/Reddit/FMP/SEC env reads
│   │       └── runtime.py         ← thread cap, report timeout, root overrides
│   │
│   ├── contracts/
│   │   ├── market.py              # Market, Horizon, normalisation, benchmarks
│   │   ├── fundamentals.py        ← data/fundamental/schemas.py
│   │   ├── periods.py             # BASIS_ANNUAL/BASIS_INTERIM vocabulary
│   │   ├── evidence.py            ← xmaf/connectors/schemas.py
│   │   ├── sentiment.py           ← xmaf/…/sentiment_node/schemas.py
│   │   ├── regime.py              ← orchestration/regime/schemas.py
│   │   ├── ownership.py           ← data/ownership/schemas.py + OwnershipRiskOverlay
│   │   ├── scoring.py             ← orchestration/combiner/schemas.py
│   │   ├── coverage.py            ← providers/base.py status types + ingestion/coverage.py
│   │   ├── reporting.py           ← orchestration/reports/view_models.py
│   │   └── versions.py            # ALL policy/schema/view version constants
│   │
│   ├── data/
│   │   ├── store/                 # UNCHANGED internal shape
│   │   │   ├── base.py engine.py records.py
│   │   │   ├── models/ repositories/ migrations/
│   │   │   └── repositories/market_screener.py   ← data/market_screener.py
│   │   ├── reference/
│   │   │   ├── universes.py       ← live_runner + datasetBuilder ticker constants
│   │   │   ├── company_names.py   ← COMPANY_NAME_OVERRIDES, CIK fallback
│   │   │   ├── india_sectors.py   ← data/fundamental/india_sectors.py
│   │   │   ├── sector_fallbacks.py
│   │   │   ├── benchmarks.py      ← sector ETF maps, FRED series map
│   │   │   └── aliases.py         ← data/news/aliases.py (store stays in evidence/)
│   │   ├── acquisition/
│   │   │   ├── base.py            # the one provider protocol
│   │   │   ├── india/             ← data/providers/india/**
│   │   │   ├── us/                ← SECFundamentalLoader, AlphaVantageClient, PriceLoader,
│   │   │   │                        data/fundamental/fmp.py, market_data.py
│   │   │   ├── feeds/             ← xmaf/connectors/{aggregator,feeders}
│   │   │   ├── ownership/         ← data/ownership/{india/nse,us/sec_edgar,discovery}
│   │   │   └── web_search/        ← data/web_search/exa.py
│   │   ├── ingestion/
│   │   │   ├── coordinator.py     ← india_coordinator (generalised)
│   │   │   ├── coverage_policy.py quality.py gap_fill.py symbol_sync.py
│   │   │   ├── rbi_source_discovery.py india_acceptance.py india_web_evidence.py
│   │   │   ├── bhavcopy/          ← bhavcopy_importer + download_india_nse_data
│   │   │   │                        + build_india_price_store (runtime-critical, §7.5)
│   │   │   ├── bootstrap.py       ← india_pipeline.py (stages)
│   │   │   ├── scheduler.py
│   │   │   └── maintenance.py     ← backup/restore/retention/price-quality repair
│   │   ├── projection/
│   │   │   └── india/             ← data/adapters/india_*.py
│   │   ├── snapshots/             ← data/fundamental/{fetcher,store,interim_overlay,
│   │   │                            pit_fundamentals,factor_definitions,ticker_maintenance}
│   │   ├── evidence/              ← data/news/{store,planner,domain_policy}
│   │   ├── ownership/             ← data/ownership/store.py (record store only)
│   │   └── imports/               ← data/screener_import/store.py
│   │
│   ├── analysis/
│   │   ├── fundamental/
│   │   │   ├── feature_builder.py score_engine.py explanation_engine.py
│   │   │   ├── model_scorer.py offline_calibrator.py model_safety.py
│   │   │   ├── feature_contract.py live_feature_builder.py
│   │   │   ├── peer_universe.py runner.py
│   │   ├── regime/                ← orchestration/regime/{engine,feature_builder,rules}
│   │   ├── sentiment/             ← xmaf/…/sentiment_node/{cascade,fusion,narrative,
│   │   │                            transcripts,engine,config,prompts}
│   │   ├── ownership/             ← data/ownership/{signals,model_features}
│   │   ├── capital_returns.py     ← reports/capital_returns.py
│   │   ├── valuation.py           ← reports/valuation.py
│   │   ├── long_term.py           ← reports/long_term_analysis.py
│   │   ├── narration/             ← both llm_provider.py + llm_explanation.py
│   │   ├── chart/                 # reserved (README preserved)
│   │   ├── macro/ risk/ portfolio/  # reserved
│   │
│   ├── scoring/
│   │   ├── engine.py rules.py confidence.py label_policy.py
│   │   ├── horizon_policy.py      # ← extracted from rules.py
│   │   ├── labels.py              # ← output/fundamental/ranked_view.assign_label + RANK_LABELS
│   │   └── dimensions.py          # ← config/fundamental.py scoring policy
│   │
│   ├── reporting/
│   │   ├── retail_view.py evidence.py terminology.py health_bands.py
│   │   ├── news_digest.py quality.py
│   │   └── render/
│   │       ├── markdown.py        ← reports/peer_review_report.py
│   │       ├── pdf_primitives.py  ← reports/pdf_report.py
│   │       └── pdf_layout.py      ← reports/layered_pdf_report.py
│   │
│   ├── pipeline/
│   │   ├── state.py graph.py metrics.py
│   │   ├── nodes/                 # + node_base.py (the 5× _copy_errors)
│   │   ├── assembly/              # ← the split of live_runner.py
│   │   │   ├── config.py          # RunRequest dataclass (replaces 31 kwargs)
│   │   │   ├── inputs.py          # snapshots, price frames, regime data
│   │   │   ├── model_features.py  # panel resolution + safety gate
│   │   │   ├── ownership.py       # overlay assembly (read only)
│   │   │   ├── evidence.py        # report evidence that reporting/ no longer loads
│   │   │   └── artifacts.py       # report/PDF/manifest writing
│   │   ├── runner.py              # run_live_pipeline()
│   │   ├── manifest.py replay.py
│   │
│   ├── interfaces/
│   │   ├── cli/
│   │   │   ├── report.py          ← cli.py           (investment-research)
│   │   │   ├── india_data.py      ← india_pipeline   (…-india-data)
│   │   │   ├── india_provider.py  ← india_provider_cli
│   │   │   ├── ops.py             ← scheduler        (…-india-ops)
│   │   │   ├── ownership.py news.py imports.py
│   │   │   ├── model_audit.py     ← model_integrity:main
│   │   │   ├── panels.py          ← prepare_phase_panel, ownership_promotion
│   │   │   └── regime.py          ← orchestration/regime_cli.py
│   │   └── http/
│   │       ├── app.py schemas.py worker.py deps.py
│   │       └── routers/{reports,screener,ingestion,catalog}.py
│   │
│   └── research/
│       ├── datasets/              ← the split of datasetBuilder.py
│       │   ├── factors.py labels.py sector_relative.py regime_features.py
│       │   ├── assembly.py checkpoints.py postprocess.py cli.py
│       │   └── india_bhavcopy.py  ← india_bhavcopy_stores + prepare_india_bhavcopy_stores
│       ├── panels/                ← phase_feature_contracts, prepare_phase_panel,
│       │                            lambdamart_parity_harness
│       ├── models/                ← models/fundamental/** (train, walk-forward,
│       │                            compare, final, common, metrics, validate, eda,
│       │                            ownership_promotion)
│       ├── evaluation/            ← evaluate_india_dataset.py
│       └── diagnostics/           ← check_india_*.py, check_us_forex_*.py,
│                                    check_india_dataset_readiness.py
│
├── scripts/                       # operator diagnostics ONLY
│   ├── inspect_exa_news_pipeline.py
│   ├── probe_indianapi_indices.py
│   ├── export_indian_api_ohlc.py
│   └── fmp_smoke_check.py         ← renamed from test_fmp_pipeline.py
│
└── tests/
    ├── test_architecture_boundaries.py       # ← NEW: §10.4 enforcement
    ├── contracts/                            # replay, manifest, golden view, PDF, versions
    ├── unit/                                 # per-layer, mirroring src boundaries
    ├── integration/                          # pipeline, ingestion, api
    ├── release/                              # ← was scripts/validate_phase*.py
    │   ├── validate_phase3_scoring_policy.py … validate_phase8_release.py
    └── fixtures/                             # ONLY real fixtures
        ├── golden_india_long_term_view.json
        └── phase0_baseline.json
```

---

## 12. File-by-file migration matrix

Verdicts: **KEEP** (stays, unchanged) · **MOVE** · **RENAME** · **SPLIT** · **MERGE** · **REFACTOR** (content changes) · **DEPRECATE** (shim retained, scheduled removal) · **DELETE** · **LEAVE** (temporarily, with justification).

### 12.1 Root modules — `src/investment_research/*.py`

| File | LOC | Verdict | Target | Note |
|---|---:|---|---|---|
| `__init__.py` | 10 | **REFACTOR** | same | Remove eager `build_graph`/`run_live_pipeline` imports. Keep `configure_native_runtime()` — it must run before scientific imports (S8). **Highest-value single change.** |
| `__main__.py` | — | **MOVE** | `interfaces/cli/__main__.py` | |
| `cli.py` | 270 | **SPLIT+MOVE** | `interfaces/cli/report.py` + `platform/serialization.py` | `_model_dump` is byte-identical to `api.py`'s |
| `api.py` | 444 | **SPLIT+MOVE** | `interfaces/http/{app,schemas,worker,deps}.py` + `routers/` | 11 routes / 3 domains |
| `paths.py` | 59 | **MOVE** | `platform/paths.py` | 37 importers — mechanical but wide |
| `environment.py` | 30 | **MOVE** | `platform/environment.py` | |
| `native_runtime.py` | 41 | **MOVE** | `platform/native_runtime.py` | Preserve import-time behaviour exactly |

### 12.2 `agents/`

| File | LOC | Verdict | Target | Note |
|---|---:|---|---|---|
| `agents/__init__.py` | 2 | **DELETE** | — | Package dissolved into `analysis/` |
| `fundamental/runner.py` | 61 | **MOVE** | `analysis/fundamental/runner.py` | |
| `fundamental/pipeline.py` | 7 | **DEPRECATE** | — | Shim; update the 2 tests, then remove |
| `fundamental/feature_builder.py` | 180 | **MOVE** | `analysis/fundamental/feature_builder.py` | |
| `fundamental/score_engine.py` | 369 | **MOVE** | `analysis/fundamental/score_engine.py` | Consumes `config/fundamental` → `scoring/dimensions.py` |
| `fundamental/explanation_engine.py` | 183 | **MOVE** | `analysis/fundamental/explanation_engine.py` | |
| `fundamental/model_scorer.py` | 355 | **MOVE** | `analysis/fundamental/model_scorer.py` | Loads bundles from `artifacts/` |
| `fundamental/offline_calibrator.py` | 618 | **MOVE** | `analysis/fundamental/offline_calibrator.py` | Despite the name, it is runtime — `model_scorer.py:21` imports it |
| `fundamental/lambdamart_feature_contract.py` | 324 | **RENAME+MOVE** | `analysis/fundamental/feature_contract.py` | |
| `fundamental/live_lambdamart_feature_builder.py` | 545 | **REFACTOR+MOVE** | `analysis/fundamental/live_feature_builder.py` | Price sourcing must be injected, not imported |
| `fundamental/live_india_feature_builder.py` | 365 | **SPLIT** | market-neutral math → `analysis/fundamental/`; India price sourcing → `data/projection/india/` | **R1/R10 violation; gap-audit §4.2 item 1.** High risk — see §13-H2 |
| `fundamental/peer_universe.py` | 562 | **SPLIT+REFACTOR** | read side → `analysis/fundamental/peer_universe.py`; materialisation + CLI → `data/ingestion/` + `interfaces/cli/ops.py` | Removes the `:540` inverted import (R2) |
| `fundamental/llm_provider.py` | 247 | **SPLIT+MOVE** | client → `analysis/narration/provider.py`; env → `platform/settings/llm.py` | **Delete the private dotenv loader and its import-time call** (D11) |
| `fundamental/llm_explanation.py` | 111 | **MOVE** | `analysis/narration/fundamental.py` | |
| `fundamental/lambdamart_parity_harness.py` | 315 | **MOVE** | `research/panels/parity_harness.py` | Offline; wire into CI (§7.5) |
| `fundamental/tests/test_offline_calibrator.py` | — | **MOVE** | `tests/unit/analysis/` | **A test inside `src/`** |
| `fundamental/tests/__init__.py` | 1 | **DELETE** | — | |
| `chart_analysis/{__init__.py,README.md}` | 2+9 | **MOVE** | `analysis/chart/` | Reserved; README carries design intent — keep |
| `macro/`, `risk/`, `portfolio/` `__init__.py` | 2 each | **MOVE** | `analysis/{macro,risk,portfolio}/` | Reserved; documented roadmap |

### 12.3 `config/` (source package)

| File | LOC | Verdict | Target | Note |
|---|---:|---|---|---|
| `config/__init__.py` | 12 | **DELETE** | — | Re-export shim |
| `config/storage.py` | 105 | **MOVE** | `platform/settings/storage.py` | |
| `config/india_data.py` | 134 | **MOVE** | `platform/settings/india_provider.py` | |
| `config/fundamental.py` | 101 | **SPLIT** | scoring policy → `scoring/dimensions.py`; `MARKET_BENCHMARKS` → `contracts/market.py`; `METRIC_DISPLAY_NAMES` → `reporting/terminology.py` | **D12/W9.** Policy masquerading as config |

### 12.4 `data/` — store, providers, ingestion, adapters

| File(s) | Verdict | Target | Note |
|---|---|---|---|
| `data/store/{base,engine,records}.py` | **KEEP** | `data/store/` | Best-designed package in the tree (S3) |
| `data/store/models/**`, `repositories/**`, `migrations/**` | **KEEP** | `data/store/` | `alembic.ini` path unchanged |
| `data/store/repositories/operations.py` | **REFACTOR** | same | Import `FetchStatus`/`SUCCESSFUL_STATUSES` from `contracts/coverage.py`, not `data.providers.base` (**R4**) |
| `data/market_screener.py` | **MOVE+REFACTOR** | `data/store/repositories/market_screener.py` | Ends the repository bypass (W14) |
| `data/model_integrity.py` | **SPLIT** | assessment → `analysis/fundamental/model_safety.py`; `main()` → `interfaces/cli/model_audit.py` | Console script target changes |
| `data/providers/base.py` | **SPLIT** | status/result types → `contracts/coverage.py`; protocol → `data/acquisition/base.py` | Resolves R4 |
| `data/providers/india/**` (10 files) | **MOVE** | `data/acquisition/india/` | Whole-directory move |
| `data/adapters/**` (6 files) | **MOVE** | `data/projection/india/` | Rename `adapters`→`projection` to distinguish from provider adapters |
| `data/adapters/india_evidence.py` | **SPLIT** | feeder class → `data/acquisition/feeds/india_stored.py`; row mapping → `data/projection/india/evidence.py` | Breaks the `adapters ↔ connectors` cycle |
| `data/ingestion/{coverage,quality,gap_fill,symbol_sync,rbi_source_discovery,india_acceptance,india_web_evidence}.py` | **MOVE** | `data/ingestion/` | `coverage.py` types → `contracts/coverage.py` |
| `data/ingestion/india_coordinator.py` | **MOVE+REFACTOR** | `data/ingestion/coordinator.py` | Generalise `IndiaCoverageReport`→`CoverageReport` with a per-market requirement registry (S5, multi-market) |
| `data/ingestion/bhavcopy_importer.py` | **MOVE** | `data/ingestion/bhavcopy/importer.py` | |
| `data/ingestion/india_pipeline.py` | **SPLIT** | stages → `data/ingestion/bootstrap.py`; CLI → `interfaces/cli/india_data.py` | |
| `data/ingestion/india_provider_cli.py` | **MOVE** | `interfaces/cli/india_provider.py` | |
| `data/ingestion/scheduler.py` | **SPLIT** | jobs → `data/ingestion/scheduler.py` + `maintenance.py`; CLI → `interfaces/cli/ops.py` | Removes the `:270` inverted import (**R3**) |

### 12.5 `data/fundamental/` — the largest single reclassification

| File | LOC | Runtime? | Verdict | Target |
|---|---:|:--:|---|---|
| `schemas.py` | 215 | ✅ | **MOVE** | `contracts/fundamentals.py` (31 importers) |
| `fetcher.py` | 535 | ✅ | **MOVE** | `data/snapshots/fetcher.py` |
| `store.py` | 250 | ✅ | **MOVE** | `data/snapshots/store.py` |
| `interim_overlay.py` | 477 | ✅ | **SPLIT** | logic → `data/snapshots/interim_overlay.py`; `BASIS_*` vocabulary → `contracts/periods.py` (**R5**) |
| `pit_fundamentals.py` | 169 | ✅ | **MOVE** | `data/snapshots/pit_fundamentals.py` |
| `factor_definitions.py` | 268 | ✅ | **MOVE** | `data/snapshots/factor_definitions.py` |
| `ticker_maintenance.py` | 62 | ✅ | **MOVE** | `data/snapshots/ticker_maintenance.py` |
| `fmp.py` | 599 | ✅ | **MOVE** | `data/acquisition/us/fmp.py` |
| `market_data.py` | 487 | ✅ | **MOVE+REFACTOR** | `data/acquisition/us/market_data.py`; retire the parquet cache when §9.3 trigger fires |
| `india_sectors.py` | 159 | ✅ | **MOVE** | `data/reference/india_sectors.py` |
| `sector_fallbacks.py` | 149 | ✅ | **MOVE** | `data/reference/sector_fallbacks.py` |
| `download_india_nse_data.py` | 635 | ✅ | **MOVE** | `data/ingestion/bhavcopy/download.py` — **runtime-critical (§7.5)** |
| `build_india_price_store.py` | 597 | ✅ | **MOVE** | `data/ingestion/bhavcopy/build_price_store.py` — **runtime-critical (§7.5)** |
| `india_bhavcopy_stores.py` | 539 | ⚠ | **MOVE** | `research/datasets/india_bhavcopy.py` — training-panel readers |
| `prepare_india_bhavcopy_stores.py` | 328 | ❌ | **MOVE** | `research/datasets/prepare_india_bhavcopy.py` |
| `build_india_membership_store.py` | 143 | ❌ | **MOVE** | `research/datasets/membership.py` |
| `evaluate_india_dataset.py` | 1,235 | ❌ | **MOVE** | `research/evaluation/india_dataset.py` |
| `check_india_dataset_readiness.py` | 1,102 | ❌ | **MOVE** | `research/diagnostics/` |
| `check_india_fmp_coverage.py` | 665 | ❌ | **MOVE** | `research/diagnostics/` |
| `check_india_nsetools_history_coverage.py` | 723 | ❌ | **MOVE** | `research/diagnostics/` |
| `check_india_provider_coverage.py` | 344 | ❌ | **MOVE** | `research/diagnostics/` |
| `check_india_yfinance_coverage.py` | 317 | ❌ | **MOVE** | `research/diagnostics/` |
| `check_us_forex_provider_coverage.py` | 489 | ❌ | **MOVE** | `research/diagnostics/` |
| **`datasetBuilder.py`** | **4,321** | ⚠ | **SPLIT (8 ways)** | see below — **highest-risk file in the repository** |

`datasetBuilder.py` split:

| Extracted | LOC | Target |
|---|---:|---|
| `US_TICKERS`, `IN_TICKERS`, `US_TICKER_CIK_FALLBACK` | ~200 | `data/reference/universes.py`, `company_names.py` |
| `US_SECTOR_ETFS`, `IN_SECTOR_ETFS`, `REGIME_FRED_SERIES` | ~40 | `data/reference/benchmarks.py` |
| `SECFundamentalLoader` | 1,167 | `data/acquisition/us/sec_fundamentals.py` |
| `AlphaVantageClient` | 377 | `data/acquisition/us/alpha_vantage.py` |
| `PriceLoader` | 283 | `data/acquisition/us/prices.py` |
| `load_india_universe_metadata`, `resolve_market_sector` | ~120 | `data/reference/universes.py` |
| factors / labels / sector-relative / regime features | ~490 | `research/datasets/{factors,labels,sector_relative,regime_features}.py` |
| dataset assembly, checkpointing, postprocess, `train_lambdamart`, `main()` | ~1,600 | `research/datasets/{assembly,checkpoints,postprocess,cli}.py`; **delete the duplicate `train_lambdamart`** in favour of `research/models/train_lambdamart.py` |

### 12.6 `data/` — remaining domain packages

| File(s) | Verdict | Target | Note |
|---|---|---|---|
| `data/news/store.py` | **MOVE** | `data/evidence/store.py` | Verdict §9.3: keep separate |
| `data/news/{planner,domain_policy}.py` | **MOVE** | `data/evidence/` | |
| `data/news/aliases.py` | **SPLIT** | store → `data/evidence/alias_store.py`; overrides+builders → `data/reference/aliases.py` | Removes the `:383` inverted import (**R3**) |
| `data/news/cli.py` | **MOVE** | `interfaces/cli/news.py` | |
| `data/ownership/schemas.py` | **MOVE** | `contracts/ownership.py` | |
| `data/ownership/store.py` | **MOVE** | `data/ownership/store.py` | Unchanged location |
| `data/ownership/{signals,model_features}.py` | **MOVE** | `analysis/ownership/` | Pure signal computation |
| `data/ownership/india/nse.py`, `us/sec_edgar.py`, `discovery.py` | **MOVE** | `data/acquisition/ownership/` | |
| `data/ownership/cli.py` | **MOVE** | `interfaces/cli/ownership.py` | |
| `data/screener_import/store.py` | **MOVE** | `data/imports/store.py` | |
| `data/screener_import/cli.py` | **MOVE** | `interfaces/cli/imports.py` | |
| `data/web_search/exa.py` | **MOVE** | `data/acquisition/web_search/exa.py` | |

### 12.7 `orchestration/`

| File | LOC | Verdict | Target |
|---|---:|---|---|
| `graph.py` | 67 | **MOVE** | `pipeline/graph.py` |
| `state.py` | 73 | **MOVE+REFACTOR** | `pipeline/state.py` — see §13-H5 |
| `metrics.py` | 171 | **MOVE** | `pipeline/metrics.py` |
| `run_manifest.py` | 533 | **SPLIT** | build/save/load → `pipeline/manifest.py`; replay reconstruction → `pipeline/replay.py`; version constants → `contracts/versions.py` |
| `nodes/*.py` (6) | 549 | **MOVE+REFACTOR** | `pipeline/nodes/` + a shared `node_base.py` (the 5× `_copy_errors`) |
| **`live_runner.py`** | **1,733** | **SPLIT (7 ways)** | `pipeline/assembly/{config,inputs,model_features,ownership,evidence,artifacts}.py` + `pipeline/runner.py`; ticker constants → `data/reference/`; DB paths → `platform/settings/`; ownership *refresh* → `data/ingestion/`; ticker catalog → `data/reference/` + `interfaces/http/routers/catalog.py`. **See §13-H1** |
| `demo_runner.py` | 27 | **DELETE** | Zero importers, not a console script, superseded by `cli.py` |
| `regime_cli.py` | 100 | **MOVE** | `interfaces/cli/regime.py` |
| `regime/{engine,feature_builder,rules}.py` | 517 | **MOVE** | `analysis/regime/` |
| `regime/schemas.py` | 55 | **MOVE** | `contracts/regime.py` |
| `regime/macro_fetcher.py` | 24 | **DEPRECATE** | Compat shim; test-only consumer |
| `combiner/{engine,rules,confidence,label_policy}.py` | 1,776 | **MOVE+REFACTOR** | `scoring/` — strip `data/`, `output/`, `run_manifest` imports (**R5**) |
| `combiner/rules.py` horizon branches | ~400 | **SPLIT** | `scoring/horizon_policy.py` — prerequisite for the documented horizon weight matrix |
| `combiner/schemas.py` | 105 | **MOVE** | `contracts/scoring.py` |
| `combiner/llm_provider.py` | 135 | **MERGE** | `analysis/narration/provider.py` (with the agents' copy) |
| `reports/view_models.py` | 243 | **MOVE** | `contracts/reporting.py` |
| `reports/retail_view.py` | 1,234 | **MOVE** | `reporting/retail_view.py` |
| `reports/report_evidence.py` | 135 | **SPLIT** | loading → `pipeline/assembly/evidence.py`; shaping → `reporting/evidence.py` (**R6**) |
| `reports/news_digest.py` | 262 | **REFACTOR+MOVE** | `reporting/news_digest.py`; store access moves to assembly (**R6**) |
| `reports/{terminology,health_bands,quality}.py` | 548 | **MOVE** | `reporting/` |
| `reports/capital_returns.py` | 330 | **MOVE** | `analysis/capital_returns.py` — see §13-H4 |
| `reports/valuation.py` | 329 | **MOVE** | `analysis/valuation.py` — see §13-H4 |
| `reports/long_term_analysis.py` | 508 | **MOVE** | `analysis/long_term.py` — see §13-H4 |
| `reports/peer_review_report.py` | 512 | **MOVE** | `reporting/render/markdown.py` |
| `reports/pdf_report.py` | 1,289 | **SPLIT+MOVE** | `reporting/render/pdf_primitives.py`; **remove the `MarketDataService` construction at :415** (**R6**) |
| `reports/layered_pdf_report.py` | 1,632 | **MOVE** | `reporting/render/pdf_layout.py`; resolve the mutual deferred import with `pdf_report` |

### 12.8 `xmaf/`

| Path | LOC | Verdict | Target |
|---|---:|---|---|
| `connectors/schemas.py` | — | **MOVE** | `contracts/evidence.py` (35 importers — widest single move) |
| `connectors/feeders/base.py` | 92 | **MOVE** | `data/acquisition/feeds/base.py` |
| `connectors/feeders/{alpaca,exa,fmp,reddit,yfinance}.py` | ~1,100 | **MOVE** | `data/acquisition/feeds/` |
| `connectors/aggregator.py` | 224 | **MOVE+REFACTOR** | `data/acquisition/feeds/aggregator.py`; replace the hard-coded feeder list with a registry so a market adds a feeder without editing the aggregator |
| `connectors/{alternative_scraper,macro_connectors}.py` | 0 | **DELETE** | Zero bytes, zero importers |
| `state_machine/nodes/sentiment_node/{cascade,fusion,narrative,transcripts,engine,config,schemas,prompts}` | ~3,600 | **MOVE** | `analysis/sentiment/`; `schemas.py` → `contracts/sentiment.py`; env reads → `platform/settings/sentiment.py` |
| `state_machine/nodes/sentiment_node/parsers/` | 103 | **DELETE** | Superseded by `transcripts/`, documented in the successor's header (§7.3) |
| `state_machine/nodes/sentiment_node/classifiers/` | 215 | **DELETE** | Superseded by `cascade/` (§7.3) |
| `state_machine/graph.py` | 100 | **DELETE** | Dead second graph with stub nodes |
| `state_machine/state.py` | 82 | **DELETE** | Dead second state; only the dead graph imports it |
| `main.py` | 147 | **DELETE** | Dead second CLI entry point |
| `output_layer/report_generator.py` + `__init__.py` | 0 | **DELETE** | Zero bytes |
| `computational_engines/{indicators,tft_gnn_model}.py` | 0 | **DELETE** | Zero bytes. **Correct the README and `CLAUDE.md` claims first** (§7.2). Recreate under `analysis/chart/` when the chart agent is built |
| `backtesting/{weight_engine,post_trade_audit}.py` | 251 | **LEAVE** → `research/backtesting/` | No source importer, but tested and designated by `MVP_Full_Architecture_Plan.md` §7. **Do not delete** |

### 12.9 `models/` and `output/`

| File(s) | LOC | Verdict | Target |
|---|---:|---|---|
| `models/fundamental/{train_lambdamart,train_lambdamart_final,train_lambdamart_walk_forward,train_india_lambdamart,compare_lambdamart_final_models,test_lambdamart_final_model,validate_lambdamart_dataset,eda_lambdamart_dataset,lambdamart_common,lambdamart_metrics}.py` | 4,811 | **MOVE** | `research/models/` |
| `models/fundamental/{phase_feature_contracts,prepare_phase_panel}.py` | 717 | **MOVE** | `research/panels/` |
| `models/fundamental/ownership_promotion.py` | 546 | **SPLIT** | logic → `research/panels/ownership_promotion.py`; `main()` → `interfaces/cli/panels.py` |
| `output/fundamental/ranked_view.py` | 51 | **SPLIT** | `assign_label` + `RANK_LABELS` → `scoring/labels.py` (**R5/W6**); `build_ranked_rows` → **DEPRECATE** (test-only consumer) |
| `output/__init__.py`, `output/fundamental/__init__.py` | 4 | **DELETE** | Package dissolved; also clears the `output/` name collision (D21) |

### 12.10 `tests/`

| Item | Verdict | Target | Note |
|---|---|---|---|
| All 90 test modules | **MOVE** | `tests/{contracts,unit,integration}/` mirroring the target boundaries | Import updates only; **12 string-path `patch()` targets need manual edits** (§13-H6) |
| `tests/report_golden_fixture.py` | **KEEP** | `tests/contracts/report_golden_fixture.py` | Builder for the golden state |
| `tests/fixtures/golden_india_long_term_view.json` | **KEEP** | `tests/fixtures/` | True fixture — **byte-identical, do not regenerate** |
| `tests/fixtures/phase0_baseline.json` | **KEEP** | `tests/fixtures/` | True fixture |
| `tests/fixtures/phase{2,3,4,5,6,7,8}*_2026-08-13.json` (11 files) | **MOVE** | `artifacts/release-evidence/2026-08-13/` | Release records, read by no test (W13). Update the 3 script defaults that write them |
| `tests/xmaf/{test_agents,test_feeders,test_pipeline}.py` | **MOVE** | `tests/unit/{analysis/sentiment,data/acquisition}/` | |
| `tests/xmaf/benchmarks/finben_eval.py` | 0 bytes | **DELETE** | |
| `tests/__init__.py`, `tests/xmaf/__init__.py` | **KEEP** | | `pythonpath = ["src","."]` makes `from tests.…` work |
| — | **CREATE** | `tests/test_architecture_boundaries.py` | §10.4 |

### 12.11 `scripts/`

| File | Verdict | Target | Note |
|---|---|---|---|
| `validate_phase3_scoring_policy.py` | **MOVE** | `tests/release/` | Release gate, not a script |
| `validate_phase4_operational_slo.py` | **MOVE** | `tests/release/` | |
| `validate_phase8_launch_concurrency.py` | **MOVE** | `tests/release/` | Update fixture output path |
| `validate_phase8_release.py` | **MOVE** | `tests/release/` | Update fixture + PDF output paths |
| `revalidate_phase3_period_semantics.py` | **MOVE** | `tests/release/` | Update fixture output path |
| `test_fmp_pipeline.py` | **RENAME** | `scripts/fmp_smoke_check.py` | `test_*` name in a non-test dir is a collection hazard |
| `inspect_exa_news_pipeline.py` | **KEEP** | `scripts/` | Genuine operator diagnostic (845 LOC) |
| `probe_indianapi_indices.py`, `export_indian_api_ohlc.py` | **KEEP** | `scripts/` | Operator probes |

### 12.12 Root, config, runtime, artifacts, docs, UI

| Path | Verdict | Note |
|---|---|---|
| `pyproject.toml` | **REFACTOR** | Console-script targets → `interfaces/cli/*`; add `[tool.ruff]`, `[tool.mypy]`; move `langgraph` to an optional extra (D24) |
| `alembic.ini` | **KEEP** | `script_location` unchanged — `data/store/migrations` does not move |
| `main.py` | **KEEP** | Behaviour must be byte-for-byte preserved |
| `requirements.txt` | **KEEP** | `-e .` passthrough |
| `.gitignore` | **REFACTOR** | Add `*.egg-info/`, `.DS_Store`, `runtime/decision_history.sqlite` |
| `.env.example` | **REFACTOR** | Document the full variable set once `platform/settings/` centralises it |
| `CLAUDE.md` | **KEEP + TRACK** | Currently untracked (D27) |
| `.claudeignore` | **KEEP** | |
| `src/stockstart_investment_research.egg-info/` | **DELETE** | Generated, stale, and diverged from `pyproject.toml` (D26) |
| `.DS_Store`, `runtime/.DS_Store` | **DELETE** | |
| `config/{model_safety.json,news_domain_policy.json,company_aliases.csv,screener_import_fundamentals_template.csv}` | **KEEP** | Versioned non-secret policy files — correctly placed |
| `config/xmaf/{settings,agents_config}.yaml` | **DELETE** | 0 bytes |
| `config/xmaf/logging.conf` | **DELETE** | Only consumer is the deleted `xmaf/main.py` |
| `data/datasets/**` | **MOVE** | → `datasets/**`; removes the `data/` collision (D21). Update `paths.py`, `.gitignore`, `datasets/README.md` |
| `artifacts/**` | **KEEP** | Layout is correct; add `release-evidence/` |
| `output/pdf/phase8_release_acceptance_2026-08-13.pdf` | **MOVE** | `artifacts/release-evidence/2026-08-13/`; delete the `output/` directory (D21) |
| `runtime/decision_history.sqlite` | **UNTRACK** | Keep the file on disk; stop versioning it (**requires human sign-off — §20**) |
| `runtime/manifests/*.json` (7) | **MOVE** | `artifacts/release-evidence/manifests/`; keep `runtime/manifests/` as ignored runtime output |
| `runtime/checkpoints/india_data_*.json` | **UNTRACK** | Resumable ingestion state; regenerable |
| `runtime/Par Yield.csv`, `runtime/imports/bis_india_policy_rate_daily.csv` | **MOVE** | `operator-inputs/` + a README recording provenance. Referenced by no code (W12) |
| `ui/{index.html,styles.css,app.js,screener.js}` | **KEEP** | Correct as static assets; `paths.UI_ROOT` unchanged |
| `docs/*.md` (12) | **KEEP**, 3 **MOVE** | Point-in-time audits → `docs/history/`; add `docs/ARCHITECTURE.md` |

---

## 13. High-risk migrations

| ID | Migration | Why risky | Mitigation |
|---|---|---|---|
| **H1** | **`live_runner.py` split (1,733 LOC → 7 modules)** | It is the convergence point for CLI, API, and library; it owns the replay branch, the digest check, and manifest lifecycle. Any behavioural drift breaks the product guarantee. It also has 21 importers and 12 test modules depending on it. | Split in the *reverse* order of risk: constants → paths → catalog → artifacts → ownership → model features → inputs, leaving `run_live_pipeline()` intact until last. Re-export every moved public name from the old location during the phase. Golden + replay + manifest tests must pass after **each** extraction, not just at the end. |
| **H2** | **`live_india_feature_builder.py` split** | It supplies 52 of 54 trained features. Changing its price source changes model inputs, which changes learned scores, which changes published scores. It is also the module that most directly touches the model-safety gate. | Do **not** change the price source in the restructure. Move the module and inject the existing `MarketDataService` through a parameter. Retiring the bypass (gap-audit §4.2 item 1) is a **separate, data-gated change** requiring the parity harness plus a walk-forward re-run. |
| **H3** | **`datasetBuilder.py` 8-way split** | 4,321 LOC, 12 source importers spanning runtime and research, and the only source of `US_TICKERS` and `build_regime_feature_frame` for the runtime path. Its `SECFundamentalLoader` is the entire US fundamental provider. | Extract leaf-first: constants → reference; `SECFundamentalLoader`/`AlphaVantageClient`/`PriceLoader` → acquisition; then research pieces. Keep `datasetBuilder.py` as a pure re-export shim for one full phase. `tests/test_lambdamart_tools.py` (1,142 LOC, 42 tests) patches `datasetBuilder.yf` and reads `datasetBuilder.REGIME_FRED_SERIES` — both must keep resolving. |
| **H4** | **Moving `capital_returns` / `valuation` / `long_term` from `reports/` to `analysis/`** | Their display-only status is currently signalled by their location. A reader could misread the move as a promotion to scoring. | Land the `scoring/`-imports-only-`contracts/` rule and the boundary test **in the same commit**, so the guarantee is strictly stronger after the move than before. Keep `test_presentation_does_not_alter_scores_or_state` green. Record the reasoning in `docs/ARCHITECTURE.md` and reference the release policy's display-only contracts. |
| **H5** | **`StockOrchestratorState` refactor** | 60 fields consumed by 6 nodes, the manifest builder, the report view, the API serializer, and 12 test modules. It carries injected service instances, so narrowing it changes the injection mechanism. | Two steps, separately validated. Step 1: move it, keep every field name identical. Step 2: separate injected services into an explicit `RunServices` object passed alongside the state, leaving data fields untouched. Never change a field name in the same commit as a structural move. |
| **H6** | **Test relocation with 12 string-path `patch()` targets** | `patch("investment_research.xmaf.connectors.feeders.exa…")` ×7, `…model_scorer…` ×3, `…nodes.fundamental_node…` ×2 silently patch nothing if the path is stale — tests pass while testing the wrong thing. | Enumerate all 12 before moving. After the move, deliberately break each patched symbol's name once and confirm the corresponding test fails. This is the only reliable check that a string patch is still bound. |
| **H7** | **`contracts/evidence.py` (was `xmaf/connectors/schemas.py`)** | 35 importers — the widest single move in the plan. It is also imported by `run_manifest.py`, so a subtle change alters replay digests. | Pure move, zero content change. Verify by hashing the module's AST before and after. Run the full replay corpus (§14.4). |
| **H8** | **Ownership refresh path consolidation** | `live_runner.py` currently *writes* ownership data during a report run via `NseOwnershipFetcher`. Moving it to ingestion changes when data is written relative to when it is read. | Preserve the trigger point exactly during the move (call the ingestion function from the same place). Only after that, and separately, change *whether* a report run may write at all — that is a cache-first policy decision requiring sign-off. |
| **H9** | **Untracking `runtime/decision_history.sqlite`** | It holds authoritative published-label hysteresis state. Untracking it means a fresh clone has no history, so `label-stability-v1` starts cold and first-run published labels may differ from a developer with history. | **Requires human decision (§20).** Options: (a) untrack and accept cold starts; (b) untrack and ship a seeded baseline under `artifacts/`; (c) keep tracked. Do not decide unilaterally. |
| **H10** | **`data/datasets/` → `datasets/`** | Touches `paths.py` constants used by 8 modules, `.gitignore` negation patterns, `artifacts/README.md`, `datasets/README.md`, README, and any operator's local symlinks. | Lowest-priority item; schedule last (Phase 9). Provide a migration note in the runbook. Keep `paths.DATASETS_ROOT` as the single source of truth so only one constant changes. |

---

## 14. Compatibility requirements

Everything in this section must be **identical before and after**, unless a row explicitly says otherwise.

### 14.1 Externally observable behaviour

| Surface | Requirement |
|---|---|
| CLI flags | All 22 documented arguments keep their spelling, type, choices, and defaults — including the deprecated `--cache-only` |
| CLI stdout | `_print_summary` text layout and the `--json` payload keys are unchanged |
| Console scripts | All 10 `pyproject` entry points keep their **names**; only their module targets move |
| Documented `python -m` invocations | The 6 module paths in the README change. **This is a breaking change** — see §14.6 |
| Exit codes | Unchanged, including the non-zero panel-audit failure |
| HTTP routes | All 11 paths, methods, query parameters, status codes, and error details unchanged |
| HTTP payload keys | `run_id`, `download_url`, `retail_view`, `source_status`, `run_metrics`, `diagnostics`, `errors`, `regime`, `sentiment`, `recommendations` unchanged |
| Rate limiting | 120 requests / 60 s per client on screener routes |
| Worker isolation | `spawn` context, 900 s default timeout, `INVESTMENT_RESEARCH_REPORT_TIMEOUT_SECONDS` |
| UI | Zero changes; it must keep working against the same endpoints |

### 14.2 Data and scoring semantics

| Contract | Requirement |
|---|---|
| Dimension weights | quality 0.25 / growth 0.20 / safety 0.20 / valuation 0.15 / investment 0.20 — **unchanged** |
| Metric membership and direction | `DIMENSION_METRICS`, `LOWER_IS_BETTER_METRICS`, `DISPLAY_ONLY_METRICS` unchanged |
| Eligibility thresholds | `MIN_SECTOR_PEER_COUNT`, `MAX_CORE_MISSING_RATIO`, `MIN_DIMENSION_METRIC_RATIO`, `MIN_ANNUAL_REVENUE_POINTS` unchanged |
| Policy versions | `combiner-v3`, `fundamental-rank-v3`, `confidence-v2`, `label-stability-v1`, `capital-returns-v1`, `valuation-v1`, `long-term-analysis-v1`, `india-sector-wacc-range-v1-2026`, `retail-view-v3…v6`, manifest `2.0` (legacy `1.0` readable) — **must not be bumped by a structural move** |
| Canonical scoring digest | `content_digest(canonical_scoring_payload(state))` must be byte-identical for every stored manifest |
| Fail-closed rules | Unstable/negative FCF, financial-sector DCF/ROIC exclusion, thin peer suppression, unsafe-model withholding — unchanged |
| PIT semantics | `filing_date <= decision_date`; period end / availability / membership / sector / price-as-of remain distinct fields |
| Display-only guarantee | Phase 6–8 output must not alter score, published label, or digest |

### 14.3 Persistence contracts

| Contract | Requirement |
|---|---|
| Canonical DB schema | No Alembic revision may be added by the restructure. `alembic upgrade head` must be a no-op |
| `alembic.ini` | `script_location = src/investment_research/data/store/migrations` unchanged (the store does not move) |
| Gen-1 DB file paths | `fundamental_agent_live`, `ownership_live`, `news_live`, `screener_import`, `tier2_verdicts`, `decision_history` keep their default paths |
| Table/column names | Unchanged in every store |
| `runtime/` layout | `cache/`, `logs/`, `reports/`, `manifests/`, `checkpoints/`, `backups/` unchanged |
| `artifacts/models/` layout | Unchanged — model bundles resolve by path |
| Environment variables | Every documented variable keeps its exact name. `platform/settings/` centralises *reading*, not renaming |

### 14.4 Replay compatibility (the hardest requirement)

The 7 committed manifests in `runtime/manifests/` are the regression corpus:

```text
live-20260725T090552Z-RELIANCE.NS-TCS.NS-HDFCBANK.NS
live-20260725T114520Z-RELIANCE.NS-TCS.NS-HDFCBANK.NS
live-20260726T173440Z-HDFCBANK.NS-AXISBANK.NS-BANKBARODA.NS-BANDHANBNK.NS
live-20260728T163311Z-FEDERALBNK.NS-BANKBARODA.NS-BANDHANBNK.NS
live-20260728T183157Z-FEDERALBNK.NS-BANKBARODA.NS
live-20260729T051202Z-SUZLON.NS
live-20260812T143430Z-CESC.NS-COALINDIA.NS-GAIL.NS
```

Every one must replay to its recorded `expected_scoring_digest` with **zero provider calls**, after every phase. Because `run_manifest.py` deserialises `FundamentalSnapshot`, `FundamentalAgentOutput`, `OwnershipRiskOverlay`, `RegimeNodeOutput`, `IngestedSignal`, and `SentimentAlphaFactor`, **any field rename, reorder, or default change in a moved schema breaks replay** even when nothing analytical changed.

### 14.5 Test contracts

| Contract | Requirement |
|---|---|
| `tests/fixtures/golden_india_long_term_view.json` | **Byte-identical.** Never regenerate to make a diff pass |
| `tests/fixtures/phase0_baseline.json` | Byte-identical |
| Test count | 707 test functions must all still exist and pass; a reduction is a defect, not a simplification |
| `pythonpath = ["src","."]` | Retained so `from tests.report_golden_fixture import …` keeps working |
| No `conftest.py` | Preserve the current convention or introduce one deliberately, not incidentally |

### 14.6 Deliberate, documented breaking changes

Only these. Each must land in the README and the runbook in the same commit.

| Change | Old | New | Rationale |
|---|---|---|---|
| Bootstrap module path | `python -m investment_research.data.ingestion.india_pipeline` | `investment-research-india-data` (already a console script) | Console script exists; module path becomes internal |
| Scheduler module path | `python -m investment_research.data.ingestion.scheduler` | `investment-research-india-ops` | Same |
| Provider CLI module path | `python -m investment_research.data.ingestion.india_provider_cli` | `investment-research-india-provider` | Same |
| Ownership/news/import CLI module paths | `python -m investment_research.data.{ownership,news,screener_import}.cli` | `investment-research-{ownership,news,screener-import}` | Same |
| Panel audit module path | `python -m investment_research.data.model_integrity` | `investment-research-audit-panel` | Same |
| `import investment_research` no longer re-exports `run_live_pipeline` / `build_graph` | `from investment_research import run_live_pipeline` | `from investment_research.pipeline.runner import run_live_pipeline` | D01. The README already documents the fully-qualified form |

**Mitigation:** in every case the console script already exists and is documented; only the module path changes. For the last row, a one-release `__getattr__`-based lazy re-export in `__init__.py` preserves the old spelling without eager import — a PEP 562 module-level `__getattr__` is the correct mechanism and keeps the closure at 2 modules.

---

## 15. Test strategy

### 15.1 Classification of the existing suite

| Class | Count | Examples | Migration treatment |
|---|---:|---|---|
| **Contract tests** — assert externally-guaranteed behaviour | ~120 | `test_report_golden.py`, `test_run_manifest.py`, `test_pdf_report.py`, `test_report_terminology.py`, `test_retail_view_*`, `test_phase3…phase8`, `test_label_hysteresis.py`, `test_score_attribution.py` | **Must never change.** They are the migration's safety net |
| **Integration tests** — multi-layer wiring | ~90 | `test_live_orchestrator_runner.py`, `test_india_pipeline_wiring.py`, `test_orchestrator_graph.py`, `test_api_ui.py`, `test_india_data_pipeline.py` | Import updates only |
| **Unit tests** — single module | ~440 | `test_regime_rules.py`, `test_combiner_rules.py`, `test_india_symbol_parsers.py`, `tests/xmaf/*` | Move with their module |
| **Release validators** (in `scripts/`) | 5 | `validate_phase{3,4,8}*`, `revalidate_phase3*` | Become `tests/release/`, gated behind an opt-in marker |
| **Live/opt-in** | 2 | `test_exa_live_acceptance.py`, `scripts/test_fmp_pipeline.py --live` | Stay opt-in; never in the default gate |

### 15.2 New tests the restructure must add

| Test | Asserts |
|---|---|
| `tests/test_architecture_boundaries.py` | The six rules of §10.4, including the deferred-import allow-list |
| `tests/test_import_closure.py` | `investment_research.platform.paths` closure ≤ 5 modules; `contracts/` closure contains no I/O library |
| `tests/test_no_import_side_effects.py` | Importing any module in `src/` (except `platform.native_runtime`) leaves `os.environ` unmodified — catches D11 and prevents recurrence |
| `tests/contracts/test_replay_corpus.py` | All 7 committed manifests replay to their recorded digest with zero provider calls |
| `tests/contracts/test_console_scripts.py` | Every `pyproject` entry point resolves to an importable callable |
| `tests/contracts/test_env_var_names.py` | Every environment variable read anywhere in `src/` appears in `.env.example` or a documented allow-list — locks the §14.3 guarantee |

### 15.3 The per-phase harness

Each phase must pass, in order:

1. **Gate A — Import health.** Boundary test, closure test, side-effect test.
2. **Gate B — Contract suite.** Golden view (byte-identical), PDF render, terminology, manifest schema, all Phase 1–8 acceptance tests.
3. **Gate C — Replay corpus.** All 7 manifests, digest-verified, zero provider calls.
4. **Gate D — Full suite.** 707 tests. Baseline recorded in Phase 0; any delta must be explained, not absorbed.
5. **Gate E — Interface smoke.** `investment-research --help`, every console script's `--help`, `main.py` boots, `GET /`, `GET /api/tickers`, `GET /docs`.
6. **Gate F — Migration no-op.** `alembic upgrade head` produces no new revision and no schema change.

### 15.4 What the strategy deliberately does not do

- **No new test framework, runner, or plugin.** The suite mixes `unittest.TestCase` (90 classes) and bare pytest functions; both run under pytest today. Converting them is unrelated churn that would obscure migration diffs.
- **No fixture regeneration.** If a golden fixture changes, the migration is wrong. That is the entire point of having it.
- **No coverage target.** Coverage is not the constraint; boundary correctness is.

---

## 16. Migration phases

Nine phases. Each is independently valuable, independently revertible, and ends at a green gate.

---

### Phase 0 — Baseline and hygiene *(no source moves)*

1. Create `../venv`, install `-e ".[api,dev,sentiment-providers,sentiment-ml,screener-xlsx]"`, run the full suite, **record the exact pass/skip/fail counts**. This is the only trustworthy baseline; the README's "709 passed, 3 skipped, 31 subtests" is a claim from 2026-08-13, not a measurement from this tree.
2. Record the current import-closure numbers and the module→module edge list as a machine-readable artifact for later diffing.
3. Untrack generated/noise files: `src/stockstart_investment_research.egg-info/`, `.DS_Store`, `runtime/.DS_Store`. Add `.gitignore` entries.
4. Move the 11 dated `tests/fixtures/phase*.json` release records and `output/pdf/*.pdf` to `artifacts/release-evidence/2026-08-13/`; update the 3 validator defaults. Delete the now-empty `output/`.
5. Move `runtime/Par Yield.csv` and `runtime/imports/` to `operator-inputs/` with a provenance README.
6. Track `CLAUDE.md`.
7. Correct the README and `CLAUDE.md` TFT/GNN claims to state the files are empty placeholders (§7.2).
8. Add `docs/ARCHITECTURE.md` stating the current (pre-migration) layering, to be updated each phase.

**Deliberately excluded from Phase 0:** untracking `runtime/decision_history.sqlite` — that is H9 and needs the §20 decision.

---

### Phase 1 — Import discipline *(the highest value-to-risk ratio in the plan)*

1. Empty `src/investment_research/__init__.py` down to a docstring, `__version__`, `configure_native_runtime()`, and a PEP-562 `__getattr__` lazy re-export of `run_live_pipeline`/`build_graph` for one release.
2. Add `tests/test_architecture_boundaries.py` in **recording mode**: it captures today's edges as the allow-list baseline and fails only on *new* violations.
3. Add `tests/test_import_closure.py` and `tests/test_no_import_side_effects.py` (the latter initially `xfail` for `agents/fundamental/llm_provider`, with the defect referenced).
4. Add `[tool.ruff]` to `pyproject.toml` with a minimal, non-reformatting rule set (`F` unused/undefined, `I` import order — check only, no autofix in this phase).

**Outcome:** closure of `paths` drops from 159 to ~2; every future violation is caught mechanically. No file moves.

---

### Phase 2 — `contracts/`

Move every cross-boundary type into `contracts/`, unchanged in content:

`data/fundamental/schemas.py` → `contracts/fundamentals.py` · `xmaf/connectors/schemas.py` → `contracts/evidence.py` (35 importers) · `sentiment_node/schemas.py` → `contracts/sentiment.py` · `orchestration/regime/schemas.py` → `contracts/regime.py` · `data/ownership/schemas.py` + `OwnershipRiskOverlay` → `contracts/ownership.py` · `combiner/schemas.py` → `contracts/scoring.py` · `reports/view_models.py` → `contracts/reporting.py` · status types from `providers/base.py` + `ingestion/coverage.py` → `contracts/coverage.py` · `BASIS_*` from `interim_overlay.py` → `contracts/periods.py` · **all** version constants → `contracts/versions.py`.

Old modules become thin re-export shims for this phase only. Resolves **R4** and part of **R5**.

**Gate C (replay corpus) is the critical gate here** — §13-H7.

---

### Phase 3 — `platform/` and `data/reference/`

1. `paths.py`, `environment.py`, `native_runtime.py` → `platform/`; `config/{storage,india_data}.py` → `platform/settings/`.
2. Add `platform/{time,serialization,cli_support}.py`; collapse `utc_now`×3, `_model_dump`×4, `_json_default`×5.
3. **Create `data/reference/`** and move: `live_runner`'s ticker constants and `COMPANY_NAME_OVERRIDES`, `datasetBuilder`'s `US_TICKERS`/`IN_TICKERS`/CIK fallback/sector-ETF/FRED maps, `india_sectors.py`, `sector_fallbacks.py`, and the alias *builders* from `news/aliases.py`.
4. Delete the three deferred inverted imports (`peer_universe:540`, `scheduler:270`, `aliases:383`) — their targets now live in `data/reference/` and `platform/settings/`. Resolves **R2** and **R3**.
5. Delete the private dotenv loader in `llm_provider.py`; route through `platform/settings/llm.py`. Un-`xfail` the side-effect test.

---

### Phase 4 — `scoring/` and `analysis/` extraction

1. `orchestration/combiner/**` → `scoring/`; extract horizon branches into `scoring/horizon_policy.py`.
2. `assign_label` + `RANK_LABELS` → `scoring/labels.py`; scoring policy from `config/fundamental.py` → `scoring/dimensions.py`. Dissolve `output/`. Resolves **R5** and **W6/W9**.
3. `agents/**` → `analysis/fundamental/`, `analysis/narration/`, `analysis/{chart,macro,risk,portfolio}/`; `orchestration/regime/**` → `analysis/regime/`; `sentiment_node/**` → `analysis/sentiment/`; `ownership/{signals,model_features}` → `analysis/ownership/`.
4. Flip the boundary test from recording to **enforcing** for `scoring/` (contracts-only) — the first hard rule.

---

### Phase 5 — Data plane

1. `data/providers/**` → `data/acquisition/india/`; `xmaf/connectors/{aggregator,feeders}` → `data/acquisition/feeds/`; `data/web_search/` and ownership connectors → `data/acquisition/`.
2. `data/adapters/**` → `data/projection/india/`; split `india_evidence.py` (feeder vs projection) — breaks the last package cycle.
3. `data/fundamental/{fetcher,store,interim_overlay,pit_fundamentals,factor_definitions,ticker_maintenance}` → `data/snapshots/`; `news` → `data/evidence/`; `screener_import` → `data/imports/`.
4. `download_india_nse_data.py` + `build_india_price_store.py` → `data/ingestion/bhavcopy/` (**§7.5** — these are runtime, not research).
5. `market_screener.py` → `data/store/repositories/`.
6. **Close bypasses**, one commit each with independent validation: regime → `PriceRepository` (gap-audit item 4); PDF charts → repository (item 2); ownership refresh → ingestion (item 3, **H8**). **Leave item 1** (India live model features) to a separate data-gated change (**H2**).
7. Generalise `IndiaCoverageReport` → `CoverageReport` with a per-market requirement registry.

---

### Phase 6 — `research/` separation

1. `models/fundamental/**` → `research/{models,panels}/`; `evaluate_india_dataset.py` → `research/evaluation/`; the six `check_*.py` → `research/diagnostics/`; `xmaf/backtesting/` → `research/backtesting/`.
2. **Split `datasetBuilder.py` eight ways** (§12.5), leaf-first, with a re-export shim held for the whole phase (**H3**). Delete its duplicate `train_lambdamart`.
3. Delete the confirmed-dead `xmaf` modules (§12.8) and the superseded `parsers/`/`classifiers/`. Delete `orchestration/demo_runner.py` and `config/xmaf/`.
4. Enforce the hard rule: **nothing outside `research/` may import `research/`**. This is the commit where the training stack leaves the runtime closure.

---

### Phase 7 — `pipeline/` and `reporting/`

1. `orchestration/{graph,state,metrics,nodes}` → `pipeline/`; add `pipeline/nodes/node_base.py`.
2. `run_manifest.py` → `pipeline/{manifest,replay}.py`.
3. **Split `live_runner.py`** (§13-H1), reverse-risk order, golden+replay green after every extraction. Introduce `pipeline/assembly/config.py::RunRequest` to replace the 31 kwargs — `run_live_pipeline(**kwargs)` keeps its signature by constructing a `RunRequest` internally.
4. `orchestration/reports/**` → `reporting/` + `analysis/{capital_returns,valuation,long_term}.py` (**H4**). Remove all I/O from `reporting/`; move evidence loading into `pipeline/assembly/evidence.py`. Resolves **R6**.
5. Enforce the `reporting/`-no-I/O rule.
6. Move `langgraph` to an optional extra; add a test asserting node-order equivalence between the LangGraph and fallback paths.

---

### Phase 8 — `interfaces/`

1. `cli.py`, `__main__.py`, and the 8 embedded CLIs → `interfaces/cli/*`, all on `platform/cli_support.py`. Update `pyproject` script targets — **names unchanged**.
2. `api.py` → `interfaces/http/{app,schemas,worker,deps}.py` + 4 routers. Route paths, payload keys, and rate limits unchanged.
3. Register previously-unregistered tools (`prepare_phase_panel`, `ownership_promotion`, regime CLI) as proper console scripts.
4. `scripts/validate_*` → `tests/release/`; rename `scripts/test_fmp_pipeline.py`.
5. Decide the screener-API duplication (§20) and document the outcome.

---

### Phase 9 — Final consolidation

1. `data/datasets/` → `datasets/` (**H10**); delete the residual `data/` root directory.
2. Reorganise `tests/` into `contracts/ unit/ integration/ release/`; verify the 12 string-path patches (**H6**).
3. Move point-in-time audits to `docs/history/`; finalise `docs/ARCHITECTURE.md`; rewrite the README's codebase map.
4. Turn on the full boundary allow-list with no grandfathered exceptions; add `[tool.mypy]` in non-blocking mode.
5. Remove every shim introduced during Phases 2–7.

---

## 17. Validation gates for every phase

| Phase | A: import | B: contracts | C: replay | D: full suite | E: interfaces | F: alembic | Phase-specific gate |
|---|:--:|:--:|:--:|:--:|:--:|:--:|---|
| 0 | baseline | baseline | baseline | **baseline recorded** | ✅ | ✅ | `git status` clean; every moved evidence file resolvable from its new path |
| 1 | ✅ | ✅ | ✅ | ✅ = baseline | ✅ | ✅ | `paths` closure ≤ 5; `from investment_research import run_live_pipeline` still works |
| 2 | ✅ | ✅ | **✅ critical** | ✅ | ✅ | ✅ | AST hash of every moved schema identical pre/post; no version constant changed |
| 3 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | Zero inverted imports into `pipeline`; side-effect test passes un-`xfail`ed |
| 4 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | `scoring/` imports only `contracts`+`platform` (**enforced**); golden view byte-identical |
| 5 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | Warm-cache run makes **zero** provider calls; each closed bypass validated in its own commit; `market_data` parquet cache unused by regime and PDF |
| 6 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | No module outside `research/` imports `research/`; `cli` closure drops measurably; parity harness green |
| 7 | ✅ | ✅ | **✅ after each extraction** | ✅ | ✅ | ✅ | `reporting/` opens no socket and no DB (asserted); LangGraph/fallback node order identical; `run_live_pipeline` signature unchanged |
| 8 | ✅ | ✅ | ✅ | ✅ | **✅ all 10 scripts + 11 routes** | ✅ | Route-by-route response-key diff vs Phase 0 capture; UI loads and screens |
| 9 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | Zero shims remain; boundary allow-list has no grandfathered entries; README map matches the tree |

**Universal stop condition:** if the golden view or any replay digest differs, **stop and revert**. Neither is ever regenerated to make a phase pass.

---

## 18. Rollback strategy

### 18.1 Structure

- **One branch per phase**, `restructure/phase-N`, merged only on a green gate table.
- **One commit per extraction** inside a phase — never "move 40 files" in one commit. `live_runner`'s split is 7 commits; `datasetBuilder`'s is 8.
- **`git mv` for every move**, so rename detection keeps history and `git log --follow` works.
- **Shims for a full phase.** A module moved in Phase N keeps a re-export shim at its old path until Phase N+1 is green. Every shim carries `# SHIM: remove in Phase N+1` so Phase 9 can find them mechanically.

### 18.2 Reversion levels

| Level | Trigger | Action | Cost |
|---|---|---|---|
| L1 | One commit fails a gate | `git revert <sha>` | Minutes |
| L2 | A phase destabilises a contract | `git revert -m 1 <merge>` | ~1 hour |
| L3 | A phase is architecturally wrong | Reset the branch to the previous phase tag | ~1 day |
| L4 | The programme is abandoned | Reset to `pre-restructure` tag | Zero — Phases 0–1 are independently valuable and can be re-landed alone |

### 18.3 Preconditions before Phase 1

1. Tag `pre-restructure` on the current `main`.
2. Phase 0's recorded suite counts, import-closure numbers, and edge list checked into `docs/history/`.
3. A captured HTTP response corpus (all 11 routes) for the Phase 8 diff.
4. A copy of `runtime/decision_history.sqlite` and the 7 manifests preserved outside the working tree.

### 18.4 The irreversible actions

Only three, all confined to Phase 0/6 and all requiring explicit sign-off:

| Action | Why irreversible | Guard |
|---|---|---|
| Deleting the dead `xmaf` modules | Content is lost from `HEAD` | Recoverable from history; the deletion commit lists each file with its zero-importer evidence |
| Untracking `runtime/decision_history.sqlite` | Loses versioned label history | **§20 decision required**; preserve a copy first |
| Deleting `egg-info` | Trivially regenerated | None needed |

---

## 19. Items explicitly NOT to change

| # | Item | Reason |
|---|---|---|
| N1 | Dimension weights, metric membership, direction sets, eligibility thresholds | Scoring semantics. Frozen by `fundamental-rank-v3` and the release policy |
| N2 | Any policy/schema/view version constant | A structural move is not a semantic change. Bumping one would falsely signal a policy change and invalidate promotion evidence |
| N3 | `tests/fixtures/golden_india_long_term_view.json`, `phase0_baseline.json` | The safety net. Regenerating them destroys the migration's only proof |
| N4 | The 7 committed run manifests | The replay regression corpus |
| N5 | `configure_native_runtime()` running at import, before scientific libraries | Fixes a real macOS OpenMP process abort |
| N6 | `spawn`-context worker isolation in the HTTP report path | Same root cause as N5 |
| N7 | PID-safe engine caching and SQLite pragmas in `data/store/engine.py` | Correct, and required by the spawned-worker model |
| N8 | `ProvenanceMixin`, `UTCDateTime`, `JSON`/`JSONB` variant | The Postgres-portability guarantee |
| N9 | The canonical store's table and column names | No Alembic revision may be added by the restructure |
| N10 | Per-ticker failure isolation in every node | A missing article must never abort a valid ticker |
| N11 | `IngestedSignal` / `ItemStatus` field names and the six-value status vocabulary | Serialized into manifests and API payloads |
| N12 | Cache-first default; refresh only on explicit request | The core operational invariant |
| N13 | Fail-closed rules (unstable FCF, financial-sector DCF, thin peers, unsafe model) | Correctness and release-policy commitments |
| N14 | `config/model_safety.json` contents, including the US quarantine | A model-governance decision, not an architectural one |
| N15 | Non-actionable public wording (neutral bands, no BUY/HOLD/AVOID) and the research-only disclosure | Compliance constraint from the release policy |
| N16 | `xmaf/backtesting/{weight_engine,post_trade_audit}.py` | Tested and designated for the future harness. Unused ≠ dead |
| N17 | The reserved agent packages (`chart_analysis` README included) | Documented roadmap markers |
| N18 | The two open functional defects (valuation method-eligibility gate; implausible-metric direction text) | Real product defects, but **functional work, out of restructure scope**. Fixing them inside a structural migration would confound the golden diff |
| N19 | The mixed `unittest.TestCase` / bare-pytest style | Unrelated churn that would obscure migration diffs |
| N20 | `ui/` implementation | Zero UI change; the endpoint contract is preserved |
| N21 | `main.py` behaviour | The documented local entry point |
| N22 | Environment variable **names** | Centralising *reads* must not rename anything documented |

---

## 20. Items that require human review

Ordered by how much they block the plan.

| # | Decision | Why it is not the architect's call | Options |
|---|---|---|---|
| **Q1** | **Untrack `runtime/decision_history.sqlite`?** (H9) | It holds authoritative published-label hysteresis state governed by `label-stability-v1`. Untracking changes first-run published labels on a fresh clone — a product-visible effect | (a) untrack, accept cold starts; (b) untrack + ship a seeded baseline under `artifacts/`; (c) keep tracked. **Recommend (b)** |
| **Q2** | **Schedule for Phases 5–7** | They touch scoring-adjacent code while the release policy freezes several contracts and organisational launch approval is pending. Doing them during a launch window is a business risk | Run Phases 0–4 now; schedule 5–7 after the Phase 3 promotion review closes |
| **Q3** | **Retire the legacy screener API?** (W14) | `/api/india/screener*` is the only generation the UI uses; `/api/screener*` has no client. Removing either is an external contract change | (a) migrate the UI to the new API and deprecate the legacy one; (b) keep both, document the split; (c) remove the unused new one. **Recommend (a)** |
| **Q4** | **Does a report run remain allowed to write ownership data?** (H8) | `live_runner` currently performs a network write during a report. Moving the call is structural; forbidding it is a cache-first policy change | (a) preserve current behaviour; (b) move refresh to scheduled jobs only. **Recommend (b), separately from the move** |
| **Q5** | **Close gap-audit §4.2 item 1 (India live model features → `PriceRepository`)?** | Changes model inputs, hence learned scores, hence published scores. Requires parity-harness evidence and a walk-forward re-run | Treat as a **data/model change**, not a restructure item. Recommend deferring until after Phase 6 |
| **Q6** | **Fold `fundamental_agent_live.sqlite` into the canonical store?** (§9.3) | Touches the primary snapshot cache; affects US and India differently | Recommend deferring; the §9.3 trigger records when to revisit |
| **Q7** | **`data/datasets/` → `datasets/`?** (H10) | Operators may hold local symlinks or mounted volumes at the current path | Low value, non-zero operational cost. Recommend Phase 9 or skip |
| **Q8** | **Adopt a formatter?** | The repo has no formatter; adopting one produces a whole-tree diff that would drown the migration | Recommend: linter now (check-only), formatter only after Phase 9 |
| **Q9** | **Should `CLAUDE.md` be tracked?** | It is agent-facing guidance; some teams keep it local | Recommend tracking — it encodes real invariants |
| **Q10** | **Correcting the README/`CLAUDE.md` TFT/GNN claim** | A documentation accuracy fix touching a published handbook | Recommend correcting in Phase 0 |

---

## 21. Architectural invariants

The permanent rules. Every one is stated so it can be checked, and the check is named.

### Determinism and reproducibility

| # | Invariant | Enforced by |
|---|---|---|
| I1 | Same inputs → same score, label, and canonical digest | `tests/contracts/test_replay_corpus.py`; `content_digest(canonical_scoring_payload(...))` |
| I2 | Replay makes zero provider calls and verifies the expected digest | Replay corpus test + `run_metrics.provider_calls == 0` |
| I3 | No wall-clock, randomness, or environment read inside a scoring path | Boundary test (`scoring/` imports `contracts`+`platform` only) + review |
| I4 | Observability never enters the canonical scoring payload | `metrics.py` contract + golden test |

### Effects and layering

| # | Invariant | Enforced by |
|---|---|---|
| I5 | `contracts/` performs no I/O | `test_architecture_boundaries` rule 3 |
| I6 | `analysis/`, `scoring/`, `reporting/` never import `data/` | Boundary allow-list |
| I7 | `scoring/` imports only `contracts/` and `platform/` | Boundary rule 4 |
| I8 | `reporting/` performs no I/O of any kind | Boundary rule 3 + a socket/DB assertion in the render tests |
| I9 | Only `data/acquisition/` opens a network connection | Boundary allow-list |
| I10 | Only `data/ingestion/` may spend provider budget or write through providers | Coordinator contract + budget ledger |
| I11 | Nothing outside `research/` imports `research/` | Boundary rule 2 |
| I12 | Importing any module (except `platform.native_runtime`) has no side effect on `os.environ` | `test_no_import_side_effects.py` |
| I13 | Every deferred internal import is on a justified allow-list | Boundary rule 6 |
| I14 | `platform.paths` import closure ≤ 5 modules | `test_import_closure.py` |

### Data correctness

| # | Invariant | Enforced by |
|---|---|---|
| I15 | Cache-first: no provider call without an explicit request | Warm-cache zero-call test |
| I16 | Point-in-time: economic period end, availability/filing date, membership period, sector availability, and price as-of are distinct fields; every decision-date lookup applies `filing_date <= decision_date` | PIT test suite; `ProvenanceMixin` |
| I17 | Fail closed: missing evidence stays unavailable — never zero, never backfilled from current data | Unavailable-path tests (required for every new factor) |
| I18 | A missing item is a status, not an exception | `ItemStatus.__post_init__`; per-ticker isolation tests |
| I19 | Market-specific code exists only in `data/{acquisition,projection,reference}` | Boundary rule 10 |
| I20 | Every normalised record carries source, fetch time, availability time, raw-payload lineage, and parser version | `ProvenanceMixin` on every model |

### Policy and presentation

| # | Invariant | Enforced by |
|---|---|---|
| I21 | Presentation never alters score, label, or digest | `test_presentation_does_not_alter_scores_or_state` |
| I22 | One typed view feeds retail, analyst, API, and PDF; audience changes detail, never score | Golden view test |
| I23 | A semantic change to scoring/confidence/label policy or a serialized view requires a version bump plus new promotion/replay evidence | `contracts/versions.py` + a test asserting version-vs-digest coupling |
| I24 | New analytical factors start display-only until coverage, unit, parity, and walk-forward gates pass | Review + the flag pattern |
| I25 | Training success does not promote a model; promotion needs a panel audit, feature parity, and walk-forward evidence | `model_safety.json` + `assess_runtime_model_frame` |
| I26 | Public wording stays non-actionable; the research-only disclosure is retained | `test_report_terminology.py` |
| I27 | Each horizon gets its own score contract; `combined_score` is never overloaded | `contracts/scoring.py` design + review (from `strategy_scoring_trending_and_agents.md` §4.2) |

---

## 22. Definition of done

The restructure is complete when **all** of the following hold.

### Structural

- [ ] The nine boundaries of §9.2 exist, and `tests/test_architecture_boundaries.py` enforces §10.2 with **zero grandfathered exceptions**.
- [ ] Top-level import closure: `platform.paths` ≤ 5 modules; `contracts/*` imports no I/O library; `data/store/engine` ≤ 12.
- [ ] Zero package-level cycles, and every remaining deferred internal import is on a justified allow-list.
- [ ] No module outside `research/` imports `research/`; the runtime closure of `pipeline.runner` contains no training module.
- [ ] No module in `src/` mutates `os.environ` at import (except `platform.native_runtime`, by design).
- [ ] No source file exceeds 800 lines except `reporting/render/pdf_layout.py`, which has an explicit exemption recorded in `docs/ARCHITECTURE.md`.
- [ ] Every `pyproject` console script resolves; no unregistered `main()` remains reachable only by module path.
- [ ] Zero shims remain from Phases 2–7.

### Behavioural

- [ ] All 707 baseline tests pass; any count delta is explained in writing.
- [ ] `tests/fixtures/golden_india_long_term_view.json` and `phase0_baseline.json` are **byte-identical to the Phase 0 baseline**.
- [ ] All 7 committed manifests replay to their recorded digest with zero provider calls.
- [ ] Every policy/schema/view version constant is unchanged.
- [ ] A route-by-route HTTP response-key diff against the Phase 0 capture is empty.
- [ ] Every CLI flag, exit code, and `--json` payload key is unchanged; all 10 console-script names work.
- [ ] `alembic upgrade head` is a no-op; no revision was added.
- [ ] The UI loads and screens against unchanged endpoints.
- [ ] A warm-cache report makes zero provider calls.

### Data-plane

- [ ] Gap-audit §4.2 items 2, 3, and 4 are closed (PDF charts, ownership refresh, regime fallback). Item 1 has a recorded, data-gated plan (Q5).
- [ ] `runtime/cache/market_data/*.parquet` is no longer read by regime or PDF rendering.
- [ ] Each Gen-1 store has a recorded consolidation verdict and trigger (§9.3).
- [ ] One provider protocol; no fifth ad-hoc client exists.

### Hygiene and documentation

- [ ] No generated artifact is tracked (`egg-info`, `.DS_Store`, checkpoints).
- [ ] `tests/fixtures/` contains only the 2 real fixtures; release evidence lives under `artifacts/release-evidence/`.
- [ ] `docs/ARCHITECTURE.md` describes the delivered architecture, and the README's codebase map matches the tree exactly.
- [ ] Every zero-byte placeholder is either deleted or documented as reserved with a README.
- [ ] No document asserts a capability that does not exist (§7.2 corrected).
- [ ] Point-in-time audits are under `docs/history/` and labelled as such.

---

## 23. Final rationale for the chosen architecture

### 23.1 Why effect-scoped boundaries rather than subject-scoped ones

The obvious restructure — group by subject (`fundamental/`, `sentiment/`, `regime/`, `ownership/`) — is the one to reject. It is what the repository already half-does (`data/fundamental/`, `models/fundamental/`, `agents/fundamental/`, `output/fundamental/` are four packages for one subject) and it has produced the exact failure visible today: each subject grows its own provider, its own store, its own CLI, its own settings, and its own copy of the shared helpers, because nothing about a subject boundary forbids any of that.

Every invariant this system exists to defend is an assertion about **effects**, not subjects:

- *cache-first* → who may open a socket
- *point-in-time* → who may read past a decision date
- *fail-closed* → who may synthesise a value
- *replay determinism* → who may read a clock, an environment, or a disk
- *presentation ≠ scoring* → who may write back into the scored state

Effect-scoped boundaries turn each of those into a one-line import rule that a test can check on every commit. Subject-scoped boundaries can express none of them. That is the whole argument.

### 23.2 Why nine boundaries and not fewer

Each survives the test *"what future change does it isolate, and what current violation does it stop?"*:

| Boundary | Isolates | Stops (currently violated) |
|---|---|---|
| `platform/` | deployment topology | 72 scattered env reads; an import-time env mutation |
| `contracts/` | manifest/replay compatibility; per-horizon score contracts | schema types spread over 5 packages |
| `data/` | Postgres cutover, provider swap, new markets | four parallel provider abstractions; four store bypasses |
| `analysis/` | four documented future agents | agents importing providers and databases |
| `scoring/` | horizon weight matrix; new policy versions | scoring importing an output formatter and a data module |
| `reporting/` | new audiences and formats | renderers reading databases and constructing providers |
| `pipeline/` | horizon-conditional routing, fan-out, new nodes | a 1,733-line god-module with 31 kwargs |
| `interfaces/` | hosted deployment, API versioning | 36 `main()` functions; an 11-route monolith |
| `research/` | model lifecycle | ~10k LOC of training code inside the runtime import closure |

Collapse any two and a currently-violated rule becomes unexpressible. `scoring/` inside `pipeline/` loses the contracts-only rule that makes the display-only guarantee structural. `analysis/` inside `data/` loses the "agents never import providers" rule the project already wrote down. `research/` inside `data/` keeps XGBoost in the report path forever.

### 23.3 Why nothing was added speculatively

No boundary anticipates a feature the repository has not documented. `analysis/chart|macro|risk|portfolio` are **existing** reserved packages, relocated, not invented. `data/acquisition/us/` receives **existing** code (`SECFundamentalLoader`, `AlphaVantageClient`, `PriceLoader`, `fmp.py`, `market_data.py`) currently misfiled. `scoring/horizon_policy.py` extracts **existing** horizon branches from `rules.py`. `research/backtesting/` receives the two **existing** modules `MVP_Full_Architecture_Plan.md` §7 designates. No `plugins/`, no `events/`, no `interfaces/` abstraction layer, no dependency-injection container, no repository abstraction over the repository layer.

Two additions are genuinely new: `data/reference/` and `contracts/`. Both are **extractions of code that already exists in the wrong place**, and each removes named, evidenced violations — `data/reference/` alone deletes three inverted imports and two runtime imports of a 4,321-line dataset builder.

### 23.4 What was considered and rejected

| Alternative | Rejected because |
|---|---|
| **Rename packages only** (`xmaf`→`sentiment`, `orchestration`→`pipeline`) | Cosmetic. Leaves every violation in §10.3 intact, including the 159-module closure and the god-module |
| **Split into multiple installable packages** (`ir-core`, `ir-data`, `ir-research`) | Correct end state for a multi-team product; wrong now. It converts every internal refactor into a release-coordination problem for a single-deployment localhost application. The §10.2 allow-list buys the same discipline at a fraction of the cost — and if package separation is ever wanted, this restructure is its precondition |
| **Hexagonal / ports-and-adapters throughout** | Would add a port interface for each of ~15 collaborations, most with exactly one implementation. `data/acquisition/base.py` and `data/projection/` already are the two ports that matter |
| **Keep `orchestration/` as one package, just split `live_runner`** | Fixes W2 but leaves reporting doing I/O, scoring importing an output formatter, research in the runtime closure, and no enforcement. Roughly a third of the value for two-thirds of the risk |
| **Domain-driven bounded contexts with an event bus** | The system is a synchronous six-step pipeline with a hard determinism requirement. Events would make replay harder, not easier |
| **Fold the Gen-1 stores into the canonical store immediately** | Would move authoritative published-label state during a structural migration, confounding the golden and replay gates. §9.3 option C defers it with recorded per-store triggers |
| **Delete everything unused** | The brief forbids it, and it would be wrong: `xmaf/backtesting/` is tested and roadmapped, the reserved agent packages are documented, and `offline_calibrator.py` is runtime despite its name |

### 23.5 The single most important sentence

This repository already contains a well-designed system: a canonical store with provenance and Postgres portability, a coverage contract that makes cache-first checkable, a manifest spine that makes replay verifiable, and a golden test that makes presentation-versus-scoring enforceable. What it lacks is any mechanism that prevents the next change from violating those designs — which is precisely why three generations of architecture now coexist, why 40 deferred imports hide the cycles, and why one line in `__init__.py` can make a 60-line path module pull in 159 modules and a machine-learning stack.

**The target architecture is therefore not a new design. It is the existing design, made enforceable.** Phase 1 delivers most of that enforcement in a handful of lines; everything after it is moving code to the side of a boundary the tests can now see.
