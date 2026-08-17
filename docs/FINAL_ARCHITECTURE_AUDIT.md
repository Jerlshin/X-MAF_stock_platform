# Final Architecture Audit

**Date:** 2026-08-17
**Auditor:** independent review; did not perform the migration
**Reviewed at:** working tree on `main`, 130 uncommitted paths, base commit `15e995e`
**Method:** dependency graph reconstructed independently from source (not from
`tests/architecture_rules.py`), then cross-checked against the repository's own
enforcement; every claim below that says "measured" was executed.

**Predecessor records:** `docs/ARCHITECTURE_RESTRUCTURE_MASTER_PLAN.md`,
`docs/ARCHITECTURE_MIGRATION_STATUS.md`, `docs/ARCHITECTURE_CONSOLIDATION_REPORT.md`,
`docs/ARCHITECTURE.md`.

---

## 1. Executive verdict

**The architecture is real, not cosmetic. It is also over-claimed in three
specific places, and one of those over-claims concealed a reproducibility
defect that has now been fixed.**

The migration did the hard part. This is not a repository whose directory tree
was rearranged: the boundaries are load-bearing, they are enforced by tests that
actually check something, and the two properties that are expensive to retrofit
— *no import-time cycles* and *no training code on the runtime path* — both hold
under independent measurement, not merely under the project's own test.

What I could not confirm is the surrounding narrative. Three claims in the
delivered documents are false as written, and I verified each by execution
rather than by reading:

| Claim | Status |
|---|---|
| "Analysis, scoring, reporting, and pipeline are market-neutral" (`ARCHITECTURE.md` §2) | **False.** Eight `market == "INDIA"` branches in `pipeline/`, two hardcoded `.NS` suffixes in `analysis/`. Corrected in the doc. |
| "Repairing [the v2 manifest defect] changes the schema version new runs emit" (E1, and `test_replay_corpus.py`) | **False.** A repair exists that changes no schema version and no emitted bytes. **Applied.** |
| "Eleven duplicated definitions collapsed" / "the India market alias set collapsed to one" | **Incomplete.** Three further duplicate vocabularies survived, two of them in the model-promotion and regime paths. **Two fixed; one left with reasons.** |

None of these is fatal. All three share a cause worth naming: **the previous
passes verified mechanisms carefully and verified their own prose loosely.** The
enforcement tests are genuinely good; the documents around them drifted ahead of
what the code does. That is the debt this audit is mostly repaying.

**Verdict on the ten qualities asked for:**

| Quality | Assessment |
|---|---|
| Coherent | **Yes.** One organising principle (effects, not subjects), applied consistently. |
| Maintainable | **Yes**, with a caveat: `StockOrchestratorState` is 60 fields of which 23 are `Any`. |
| Modular | **Yes.** 291 modules, 0 import cycles, closures bounded and measured. |
| Testable | **Yes.** 839 passing; the enforcement tests fail loudly when made vacuous. |
| Extensible | **Partly.** New providers and models: clean. New markets: **not clean.** New horizons: **not clean.** |
| Reproducible | **Yes, now.** Was 6/7 manifests replayable; is 7/7. One PIT boundary was host-dependent; fixed. |
| Production-oriented | **Yes.** Fail-closed defaults, safety gate, budgets, one convergence point. |
| Research-friendly | **Yes**, and this is the strongest part of the design. |
| Internally consistent | **Now yes.** Was not — see the three claims above. |
| Future-proof | **For the documented roadmap: mostly.** The chart agent and new providers fit. A third market does not fit without touching the runner. |

**Ready for continued feature development: yes.** See §20 for the conditions.

---

## 2. Architecture actually implemented

Nine layers, ordered by permitted side effect rather than by subject. This is
the correct organising principle for this system and it is the single best
decision in the plan: every invariant the product depends on (*cache-first*,
*point-in-time*, *fail-closed*, *replay determinism*, *presentation ≠ scoring*)
is an assertion about effects, and effect-scoped boundaries turn each one into
an import rule a test can check. Subject-scoped boundaries could express none of
them.

Measured shape:

| Layer | Files | Lines | Role |
|---|---:|---:|---|
| `platform/` | 13 | 682 | paths, env, time, settings, native runtime — stdlib only |
| `contracts/` | 15 | 2,415 | every cross-boundary type + factor formulas + version constants |
| `data/` | 108 | 20,447 | store, reference, acquisition, projection, ingestion, domain stores |
| `analysis/` | 57 | 11,432 | fundamental, regime, sentiment, ownership, valuation, capital returns |
| `scoring/` | 6 | 1,832 | combiner, rules, confidence, label policy |
| `reporting/` | 10 | 5,455 | view models, terminology, markdown + PDF renderers |
| `pipeline/` | 23 | 3,361 | state, graph, nodes, assembly, runner, manifest, replay |
| `interfaces/` | 21 | 1,679 | 9 CLI modules, HTTP app + 4 routers |
| `research/` | 35 | 15,937 | offline ML lifecycle — imported by nothing below it |

The convergence point is real: CLI, HTTP worker, library callers and release
validators all reach `pipeline/runner.py::run_live_pipeline()`, whose signature
is pinned parameter-by-parameter. `runner.py` owns sequence only; `assembly/`
owns work. I read the whole of `runner.py` looking for analytical logic that had
leaked back in and found none.

---

## 3. Dependency assessment

I rebuilt the graph from source with my own AST walker, resolving relative
imports and distinguishing top-level from function-local from `TYPE_CHECKING`.

**Measured: 291 modules, 732 internal edges.**

### Import-time cycles: zero

Tarjan over the non-deferred, non-`TYPE_CHECKING` edge graph finds **no strongly
connected component larger than one node**. This is the claim most likely to be
quietly false after a large migration — deferred imports are the standard way a
cycle hides from static tooling — and it holds. Four package-level mutual
dependencies exist (`data.acquisition ↔ data.evidence`,
`data.acquisition ↔ data.projection`, and two inside `research/`), but none
closes a module-level import-time loop.

### Cross-layer violations: 26 unique pairs

Against the allow-list published in `ARCHITECTURE.md` §3, at top-level layer
granularity:

| Edge | Pairs | Character |
|---|---:|---|
| `analysis → data` | 10 | The genuine one. Feature builders default-construct `MarketDataService`; `peer_universe` opens the snapshot store. 5 of the 10 read `data/reference/`, which is enforced I/O-free, so those carry no effect. |
| `contracts → analysis` | 3 | `TYPE_CHECKING` only. Annotation-only, documented at the site. |
| `reporting → analysis` | 3 | The three display-only engines computed inside `build_retail_report_view`. |
| `data → analysis` | 3 | Peer/scheduler refresh reaching for the membership rules they write. |
| `interfaces → analysis` | 2 | Two diagnostic CLIs. Routing them through `pipeline/` would invent a pass-through. |
| `reporting → scoring` | 1 | One label mapping. |
| `reporting → pipeline` | 1 | `TYPE_CHECKING` only. |
| `data → research` | 1 | Deferred, allow-listed, asserted deferred. |
| `api`/`__main__` → `interfaces` | 2 | Entry-point aliases. |

The repository's own count is 32 because it splits `data/` into six sub-layers
and counts intra-`data` crossings I do not. **The two counts agree on
substance:** neither finds a misplaced module, and both find the same single
mechanism problem — `analysis/` constructing its own data collaborators.

I agree with the previous pass's decision to leave that one open. Closing it
means making `MarketDataService` and the regime frame mandatory constructor
arguments, which changes a public default on a path that cannot be executed in
this checkout. Refactoring blind, on the one path with no working test, would be
worse than the debt.

### Direction of the research boundary: verified by execution

Not inferred. I imported `pipeline.runner` in a fresh subprocess and counted
`sys.modules`:

```
175 internal modules loaded, 0 from research/
```

This is the strongest structural property in the repository. It is enforced two
ways — statically with a one-entry allow-list that must stay deferred, and by
execution in fresh subprocesses — because static analysis alone can be satisfied
by a deferred import that still runs on every call.

---

## 4. Boundary assessment

### What is genuinely enforced

| Mechanism | Verdict |
|---|---|
| `scoring/` imports only `contracts` + `platform` | **Hard-enforced, no grandfathering.** This is what makes "presentation ≠ scoring" structural rather than conventional: the capital-returns, valuation and long-term engines are *unreachable* from the code that computes a published score. |
| `research/` is one-way | **Hard-enforced**, one deferred allow-listed entry, plus an execution test. |
| `contracts/`, `reporting/`, `data/reference/` import no I/O library | **Enforced.** I verified `data/reference/` independently: no `open`, no `sqlite3`, no `requests` anywhere in its 8 modules. |
| Every recorded violation carries a written reason | **Enforced**, and a reason left behind for a fixed edge fails too. This is the best single idea in the enforcement suite — it converts *recorded* debt into *reviewed* debt. |
| No import-time environment mutation | Enforced, and was repaired after being found vacuous. |

### Where the enforcement has blind spots

**P3 — `importlib.import_module` with a string literal is invisible to the AST
checker.** The boundary test parses `ast.Import` and `ast.ImportFrom` only. Two
modules use dynamic imports today (`__init__.py`'s PEP 562 lazy re-exports and
`api.py`'s four-module forwarder); both are benign and both are deferred or
within-layer. But nothing prevents a future module from crossing any boundary
this way with the test staying green. Worth a grep-based companion check.

**P3 — "Reporting performs no I/O" is enforced as "imports no database, HTTP or
provider library".** That is narrower than the words. `reporting/render/
pdf_layout.py:210` and `pdf_primitives.py:514` both `mkdir` and write a file.
The property that actually matters — a renderer is a deterministic function of
the state it was handed, and opens no socket — does hold. The wording overstates
it.

---

## 5. Data-flow assessment

I traced each path by reading code, not the plan. The consolidation report's §4
is accurate; I found no undocumented path and one under-stated one.

- **Fundamentals (India):** providers → `data/acquisition/india/*` → normalised
  parser → `india_coordinator` → canonical store → `data/projection/india/` →
  `FundamentalSnapshot` → assembly → analysis → scoring → reporting. Clean.
- **Fundamentals (US):** yfinance/FMP → `data/snapshots/fetcher.py` →
  `fundamental_agent_live.sqlite` → same contract. **Two snapshot stores remain**
  (escalation E5). Genuinely two sources of truth, correctly documented, trigger
  conditions genuinely unmet.
- **News/sentiment:** feeders → `IngestedSignal` → aggregator → ingestion node →
  cascade → fusion → combiner. For India the runner injects
  `IndiaStoredEvidenceFeeder` so provider I/O happens pre-graph and the graph
  sees only PIT-filtered repository evidence. This is a good seam.
- **Model artifacts:** promotion evidence verified on **every** load, then the
  safety gate (`config/model_safety.json`) decides. US quarantined, India
  conditional on a 120-day freshness ceiling. A withheld frame falls back to
  deterministic scoring. Correct fail-closed direction throughout.

**Four canonical-store bypasses remain open** (regime fallback, PDF chart
provider, ownership refresh during a report run, India live model features).
Each is documented; the last changes published scores and is properly gated
behind the parity harness. I agree with treating it as a data/model change.

---

## 6. Model / research assessment

**This is the strongest part of the architecture and it deserves saying so.**

The split between the training stack and the inference contract is not a naming
convention — it is enforced by execution and it is oriented the right way round.
`analysis/fundamental/{inference,ensemble,price_features,artifact_promotion,
calibration}.py` hold the shared half, and **research imports them back rather
than keeping copies.** The reasoning is exactly right: a cross-sectional
transform, a price-feature window, or a calibrator bin boundary that differed
between training and inference would silently corrupt every published score, and
no test that only trains would notice.

That makes the one exception I found a real defect rather than a nit:

**P2 — `normalize_phase_market` was duplicated byte-identically** between
`analysis/fundamental/artifact_promotion.py:40` (the runtime promotion gate) and
`research/panels/phase_feature_contracts.py:162` (the training panel contract).
These two modules write and read *the same file*: training stamps the market
into the promotion evidence, runtime resolves it to decide whether the artifact
may score. A drift between them would surface as a silently withheld model, not
as an error naming its cause — the precise failure mode the design exists to
prevent, in the precise place it claims to have prevented it. **Fixed:** research
now imports the runtime definition.

**Deferred, correctly:** the model-scoring path has still never been executed in
this environment. `artifacts/models/**` contains only `.gitkeep`. Ten of the
thirteen failing tests need it. Both previous passes said running it should be
the next session's first act, and I repeat that: everything about the inference
contract is verified by structure and argument, not by a scored model.

---

## 7. Agent assessment

"Agents" here means the six graph nodes and the sentiment cascade.

The nodes are genuinely thin — the largest is `ingestion_node.py` at 153 lines,
and all six do failure isolation per ticker and delegate to `analysis/` and
`scoring/`. `node_base.py::copy_errors` collapsed five byte-identical private
copies of the error carry-forward contract, which was the right call.

The sentiment cascade (Tier 0 deterministic → optional FinBERT → optional local
LLM → fusion) degrades correctly: I confirmed by running that missing models
record a fallback and stay neutral rather than triggering a download.

**P4 — `analysis/sentiment/config.py` reads 15 thresholds from the environment
at import time**, freezing them for the process and making a library caller's
`os.environ` changes inert. Already recorded by the previous pass; unchanged.
Not fixed here because it touches the sentiment scoring path.

**P3 — `research/backtesting/` is referenced only by its own test.** This is
exactly the pattern the consolidation pass used to justify deleting
`reporting/ranked_table.py` ("a dead branch kept alive by its own test"). Here it
was retained under plan N16 ("unused is not dead"). Both calls may be defensible;
applying opposite reasoning to the same evidence in the same pass is not. Pick
one rule.

---

## 8. Orchestration assessment

`run_live_pipeline` is a well-built composition root. `RunRequest` → `ResolvedRun`
replaced 31 threaded keyword arguments and gives one authoritative answer to
"may this run refresh", previously recomputed at eight call sites. The live and
replay paths are properly separated and do not converge.

`NODE_SEQUENCE` declared once, with both backends derived from it, is a good fix
— three declarations of node order could drift in a way only one test would
catch.

**P2 — `StockOrchestratorState` mixes data with live collaborators.** It is a
60-field `TypedDict(total=False)` with 23 `Any`-typed fields, and it carries open
handles (`news_store`, `label_policy_store`, `ingestion_feeder`, `regime_engine`,
`combiner_engine`, `sentiment_processor`) in the same dict that
`build_manifest` serialises. Nothing serialises the handles today because the
builder reads an explicit key list — but the contract does not prevent it, and
this is why the state has to be untyped. This is the main thing I would change
next: split the injected collaborators out of the state into a run context, and
the remaining data fields can be typed properly.

The `precomputed_*` / `replay_*` prefill design, by contrast, is a good decision:
replay reuses the same nodes rather than branching them.

---

## 9. Reporting assessment

The "one typed view" invariant holds — retail, analyst, API and PDF all render
from `contracts/reporting.py` + `reporting/retail_view.py`, and audience changes
detail rather than score. Closing R6 (renderers no longer construct a
`MarketDataService`, `news_digest` no longer opens the store) was correct and
important: a renderer that opens a network connection mid-report invalidates
every replay.

Remaining coupling, all documented and all reasonable:

- `retail_view` computes the three display-only analytics inline rather than
  reading them from state, so it imports `analysis/`. Moving them into the report
  node changes *when* they run for every caller including replay. Agreed —
  leave it.
- `render/markdown.py` imports one label mapping from `scoring/`. The
  alternative (putting the label on `FundamentalAgentOutput`) changes a contract
  that feeds the manifest digest. Agreed — leave it.

**P3 — `FINANCIAL_SECTOR_TOKENS` existed twice**, in `contracts/factor_definitions.py`
and `reporting/terminology.py`, with different memberships. I checked whether
this was a live divergence and it was not: both match by substring, so `"bank"`
already covers `"banks"` and `"banking"`. It decides two things that must agree —
whether the industrial DCF/Altman-Z formulas are withheld, and whether the
matching retail explanation is suppressed — so a future edit to one would
desynchronise a fail-closed rule from its own explanation. **Fixed** by importing
the contract definition; behaviour identical.

---

## 10. Configuration assessment

Configuration is **fragmented across three unrelated mechanisms** with no
registry and no test tying them together:

1. `platform/settings/{storage,runtime,india_provider,model_artifacts}.py` — typed
   deployment paths. Good.
2. `config/*.json` + `config/*.csv` — policy files (`model_safety.json`,
   `news_domain_policy.json`, `company_aliases.csv`). Good, and versioned.
3. **~40 environment variables read by `os.getenv` scattered across 25 modules.**
   No registry, no validation, no single place to discover them.

That third mechanism produced a concrete, silent defect:

**P2 — `.env.example` documented three variables the code never reads, and
omitted the ones it does.** It listed `ALPACA_API_KEY` and `ALPACA_SECRET_KEY`;
`feeders/alpaca.py:37` reads `ALPACA_API_KEY_ID` and `ALPACA_API_SECRET_KEY`. It
listed `REDDIT_USER_AGENT`, which nothing read, and omitted `REDDIT_USERNAME` and
`REDDIT_PASSWORD`, which `feeders/reddit.py` requires. **An operator who filled in
the template got working FMP credentials and silently non-functional Alpaca and
Reddit ones** — the feeder reports "no credentials" and the run continues.
**Fixed:** the template now matches the code, and `REDDIT_USER_AGENT` is actually
read (default unchanged, so no deployment's outward identity shifts).

**P3 — the hardcoded Reddit User-Agent is `"XMAF-IngestionBot/1.0"`.** The
consolidation report §1.5 states the absorbed project's name was renamed
everywhere. This instance survived, and it is the one that is sent to a third
party. Now env-overridable; the default is deliberately left alone because
changing it is an outward-facing decision, not an audit's call.

---

## 11. Testing assessment

**839 passing, 13 failing, 7 skipped, 31 subtests** after this audit's changes
(825/13 before).

**The 13 failures are genuinely environmental.** I did not take this on trust —
I ran them and read the exceptions:

- 10 × `FileNotFoundError: Missing LambdaMART feature contract: artifacts/models/us/.../feature_columns.json`
- 1 × `FileNotFoundError: India membership store is missing: .../pit_membership.parquet`
- 2 × assertion on empty sector/symbol data from an unpopulated `india_ingestion.sqlite`

Every one names a missing input. None is an `ImportError`, an `AttributeError`,
or a stale patch target — which is what migration damage would look like.

**The enforcement suite is unusually good.** Three properties I want to credit
specifically:

- A *fixed* violation fails the build just as a *new* one does, so the baseline
  can only shrink deliberately.
- `test_every_recorded_violation_has_a_reason` fails both ways — an unexplained
  violation and a reason left behind for a resolved edge.
- The research-import allow-list asserts its entries are **deferred**, not merely
  present.

**Where the previous pass was right to be worried:** it found three mechanisms
that were passing while checking nothing (a module sample where 8 of 9 names no
longer existed; `ruff` F401 disabled behind a stale exemption; a baseline that
recorded quantity but not acceptance). That is the correct thing to hunt for, and
finding three suggests hunting again periodically.

**P3 — five documents in `docs/` describe the pre-migration tree.**
`MVP_Full_Architecture_Plan.md`, `strategy_scoring_trending_and_agents.md`,
`Factor_Coverage_And_Web_Search_Proposal.md`,
`India_Data_Ingestion_Layer_Implementation_Plan.md` and `Exa_News_And_Quant_Data_Plan.md`
reference `xmaf/`, `orchestration/`, `agents/`, `config/fundamental.py` — none of
which exist. `test_documentation_paths.py` covers only the "current handbooks",
and CLAUDE.md points readers at two of these five as roadmap documents. A reader
following them navigates a tree that is gone.

---

## 12. Reproducibility assessment

This is the system's defining property, so I probed it hardest. Two real defects
found; both fixed.

### P1 — one committed manifest was permanently unloadable. **Fixed.**

`ScoringInputBundleV2` gained six fields (`price_frames`,
`benchmark_price_frame`, `company_profiles`, three `enable_*`) without a schema
version bump. The digest validator re-derived the digest from the *parsed model*,
so pydantic filled those six with defaults, the defaults entered the dump, and
the recorded `bundle_digest` could never match again. The 2026-08-12 manifest —
real release evidence — could not be read at all.

The previous passes escalated this as **E1**, on the stated grounds that
"repairing it changes the manifest schema version new runs emit, which is a
product decision." **That reasoning is wrong, and I measured it:**

```
recorded bundle_digest : bba19a51...63434bf8
digest of stored bundle: bba19a51...63434bf8
MATCH: True
```

The recorded digest is *already* exactly the digest of the bundle as stored on
disk. The defect is entirely in the reader. Verifying against the stored payload
instead of a reparse:

- makes the manifest loadable and replayable (7/7, was 6/7);
- changes **no** schema version and **no** emitted bytes — for a freshly built
  manifest the stored payload *is* the model dump, so the digest is identical;
- is the **stronger** check of the two, because it verifies what a reader
  actually loaded rather than a reconstruction of it;
- left all six previously-loadable manifests replaying to **byte-identical**
  digests, which is the evidence that it altered no reader semantics.

The manifest files themselves were not touched — `file_sha256` is unchanged for
all seven, and `test_manifest_files_are_unmodified` still passes. What changed is
`tests/fixtures/replay_corpus_baseline.json`, deliberately, recording the newly
measured digest and the full history of why. A new test,
`test_bundle_digest_verifies_against_the_bundle_as_stored`, asserts the invariant
for all seven so a future in-place schema extension cannot orphan another
manifest unnoticed.

### P2 — the point-in-time boundary depended on the host's timezone. **Fixed.**

`platform/time.py::known_by_datetime` is, per CLAUDE.md, "where 'what may this
decision see' is decided". It resolved "is this as-of date today?" against
`date.today()` — the *machine's local* date. Measured, same instant, same
command:

```
TZ=UTC                  known_by(2026-08-17) = 2026-08-17T06:56:01Z   (now)
TZ=Asia/Kolkata         known_by(2026-08-17) = 2026-08-17T06:56:01Z   (now)
TZ=America/Los_Angeles  known_by(2026-08-17) = 2026-08-17T23:59:59Z   (end of day)
TZ=Pacific/Midway       known_by(2026-08-17) = 2026-08-17T23:59:59Z   (end of day)
```

A seventeen-hour difference in the visibility window from host timezone alone.
On any machine west of UTC this also **directly contradicts the function's own
docstring** — "*Today* means now, not end of day, so a run cannot see filings
that have not happened yet." No future data leaks today (nothing filed in the
future exists yet), but the window is host-dependent, which is a reproducibility
violation in the one function the whole PIT story rests on. Resolving "today" in
UTC makes the documented invariant true everywhere. `tests/test_point_in_time_
boundary.py` pins it across five zones.

**This is behaviour-affecting on hosts west of UTC** and is a one-line revert if
the maintainer disagrees. I judged it a defect rather than a policy because the
code contradicted its own contract.

### Also found and fixed while testing the above

**P3 — a whitespace-only `--as-of-date` raised instead of meaning "today".**
`str(value or today).strip()` let `"   "` pass the `or` (truthy), strip to `""`,
and reach `fromisoformat("")`. Now stripped before the emptiness test.

### What holds

- Replay makes zero provider calls and verifies its digest; strict mode raises.
- All 7 manifests replay **self-consistently** across two passes (measured).
- `material_events` is a live-only input whose *effect* is captured in
  `published_labels`, so replay reproduces it without needing the input. I
  checked this specifically because an uncaptured scoring input would be a P0;
  it is correct.
- All 17 version constants unchanged. No structural move bumped one.
- `golden_india_long_term_view.json` and `phase0_baseline.json` are
  **byte-identical**, verified by `git diff` after every change.

---

## 13. Future-proofing assessment

Judged only against the documented roadmap (`MVP_Full_Architecture_Plan.md`,
`US_Track_And_Chart_Agent_Guide.md`, `strategy_scoring_trending_and_agents.md`).

| Direction | Verdict |
|---|---|
| **New providers** | **Clean.** Add a feeder implementing the base Protocol; the aggregator composes by list. |
| **New models** | **Clean.** `MARKET_MODEL_CONFIGS` and `MARKET_CONTRACT_CONFIGS` are keyed registries; the safety gate and promotion verification are per-market policy files. |
| **New agents (chart node)** | **Clean.** `NODE_SEQUENCE` is one tuple; `analysis/chart/` is reserved; state is `total=False`. The roadmap's deterministic-first chart agent fits without structural change. |
| **Storage backends** | **Clean for India** — canonical store behind a projection seam. Constrained for US, which still reads `fundamental_agent_live.sqlite` directly (E5). |
| **Reporting formats** | **Clean.** One typed view; renderers are pure functions of it. |
| **API evolution** | **Constrained by choice.** Two screener generations coexist (E3). Documented, escalated, not architectural. |
| **Backtesting** | **Clean.** `research/backtesting/` is off the runtime path; the harness can grow without touching runtime. |
| **Research isolation** | **Excellent**, and measured. |
| **New markets** | **NOT clean.** See below. |
| **New horizons** | **NOT clean.** See below. |

### P2 — a third market is not a projection module, it is eight edits to the runner

`ARCHITECTURE.md` §2 claimed the market axis is confined to acquisition,
projection and reference. Measured, it is not:

| Location | Form |
|---|---|
| `pipeline/runner.py:250,269,292,323` | four `run.is_india` branches selecting entirely different code paths (preflight, report evidence, evidence feeder, ownership refresh) |
| `pipeline/assembly/config.py:115` | `is_india` is a first-class property of `ResolvedRun` |
| `pipeline/assembly/inputs.py:158,175,328` | three `== "INDIA"` branches |
| `pipeline/assembly/model_features.py:238` | one |
| `pipeline/assembly/ownership.py:49` | one |
| `analysis/fundamental/live_india_feature_builder.py:54` | `ticker = f"{ticker}.NS"` literal |
| `analysis/fundamental/peer_universe.py:240` | `if not ticker.endswith(".NS")` literal |

Two distinct shapes are mixed here. The **keyed registries** (`MARKET_CONTRACTS`,
`MARKET_MODEL_CONFIGS`, `MARKET_BENCHMARKS`, `MARKET_REGIME_SYMBOLS`) are
genuinely extensible — a new market is a new dict entry. The **binary
conditionals in `pipeline/`** are not: the composition root has an India/not-India
shape, and a third market means finding and editing every branch, with no test
that would notice a missed one.

**Recommended alternative:** a `MarketProfile` resolved once in `ResolvedRun`,
carrying `preflight`, `evidence_feeder`, `report_evidence_loader`,
`ownership_refresh`, `ticker_suffix`. The eight conditionals become one lookup,
and the two `.NS` literals become `normalize_ticker_for_market`, which already
exists in `contracts/market.py`. **Migration cost:** moderate — one new type, ~8
call sites, no scoring change, fully testable without model artifacts. **Risk of
leaving it:** a third market is a scattered edit across the composition root, and
the fail-closed rule that protects unknown markets protects at the *boundary*
(`normalize_market` raises), not at these branches, which silently take the US
path.

I did **not** fix this. It is a design change, not a defect, and it should be
done when a third market is actually on the roadmap rather than speculatively. I
corrected the false claim in `ARCHITECTURE.md` so nobody plans against it.

### P3 — the horizon axis is inline conditionals, not a registry

`contracts/scoring.py:89` closes the set to
`Literal["long_term","short_term","intraday"]`, and `scoring/rules.py` branches
on it at lines 173, 467, 469 and 565 with inline scale factors
(`horizon_scale = 1.0 if investment_horizon == "long_term" else 5.0/3.0`).
`scoring/engine.py:242` gates label stability on `== "long_term"`.

The roadmap explicitly wants the short-term path built out. That is workable
inside the current three, but a fourth horizon is a `Literal` edit plus four
scattered conditionals plus a version bump. A `HorizonPolicy` keyed by horizon
would match how the market registries already work. Not urgent; note it before
the chart agent lands, because that is when the short-term path grows.

---

## 14. Findings ranked

### P0 — correctness / security / data integrity critical

**None.** I looked specifically for: an uncaptured scoring input (checked
`material_events` — correct), a clock or environment read inside the replay path
(none), a provider call reachable from replay (none), and a scoring digest that
varies across runs (7/7 self-consistent). None found.

### P1 — architectural defect to fix now

| # | Finding | Status |
|---|---|---|
| 1 | Manifest `bundle_digest` verified against a reparse rather than the bytes on disk. One committed manifest permanently unloadable; any future in-place schema extension silently orphans every prior manifest. | **FIXED** |

### P2 — should be fixed

| # | Finding | Status |
|---|---|---|
| 2 | PIT boundary resolved "today" against the host's local date — 17-hour window difference by timezone, contradicting its own docstring. | **FIXED** |
| 3 | `normalize_phase_market` duplicated between the runtime promotion gate and the training panel contract — the exact drift the research boundary exists to prevent. | **FIXED** |
| 4 | `.env.example` named three variables the code never reads and omitted the ones it does; Alpaca and Reddit credentials silently non-functional. | **FIXED** |
| 5 | `REGIME_FRED_SERIES` duplicated between `data/acquisition/us/market_data.py` and `data/reference/benchmarks.py`. | **FIXED** |
| 6 | Market axis not confined to acquisition/projection/reference; 8 conditionals in `pipeline/`, 2 `.NS` literals in `analysis/`. Doc claim was false. | **Doc corrected; code left** (§13) |
| 7 | `StockOrchestratorState` mixes data with live collaborators; 23 of 60 fields `Any`. | **Left** (§8) |

### P3 — can wait

| # | Finding | Status |
|---|---|---|
| 8 | `FINANCIAL_SECTOR_TOKENS` duplicated in `contracts/` and `reporting/` (semantically equivalent, would drift). | **FIXED** |
| 9 | Deprecated naive `datetime.utcnow()` in `analysis/fundamental/explanation_engine.py` and `research/models/calibrator.py`. | **FIXED** (byte-identical output preserved) |
| 10 | Whitespace-only as-of date raised instead of defaulting to today. | **FIXED** |
| 11 | Reddit User-Agent hardcoded to `XMAF-IngestionBot/1.0` — last surviving instance of the renamed project. | **Made configurable; default unchanged** |
| 12 | `analysis/model_integrity.py:126` carries a third market-alias map, narrower than `contracts/market.py`. Unreachable from the runner (market is normalised first) and fails closed on an unknown key. | **Left** — changing it would alter fail-closed semantics of the safety gate |
| 13 | `importlib.import_module` string imports invisible to the AST boundary checker. | Left |
| 14 | "Reporting performs no I/O" is enforced only as "no DB/HTTP/provider imports"; PDF renderers write files. | Left |
| 15 | `research/backtesting/` referenced only by its own test — opposite treatment to `ranked_table.py` in the same pass. | Left |
| 16 | Five `docs/` documents describe the pre-migration tree. | Left |
| 17 | `scripts/migrate_module.py --shim` can regenerate the 110 shims Phase 9 deleted. | Left |
| 18 | `api.py::__getattr__` resolves names across four modules by order; a collision resolves silently. | Left |
| 19 | Horizon axis is inline conditionals plus a closed `Literal`. | Left (§13) |
| 20 | `_iso_date` and `_change` duplicated within the ownership modules. | Left |
| 21 | `ARCHITECTURE.md` said "10 CLI entry points"; there are 9 CLI modules / 9 CLI console scripts (11 with research). | **Doc corrected** |

### P4 — stylistic / preference

| # | Finding |
|---|---|
| 22 | `analysis/sentiment/config.py` reads 15 thresholds at import time. Already recorded by the previous pass. |
| 23 | `build_graph()` resolves node functions via `globals()[...]` so tests can substitute them — documented, but the wiring is not statically checkable. |
| 24 | `ruff` F841 still ignored; the seven unused locals are all in offline code. |
| 25 | No type checker configured. |

---

## 15. Fixes performed

Ten changes. Every one was made minimally, tested in isolation, then re-validated
against the full suite.

| # | File | Change |
|---|---|---|
| 1 | `pipeline/manifest.py` | `_assert_bundle_digest` verifies against the bundle as stored on disk, passed through pydantic validation context by `load_manifest`. In-memory builds still verify the full model dump. |
| 2 | `tests/test_replay_corpus.py` | Added `test_bundle_digest_verifies_against_the_bundle_as_stored` for all 7; rewrote the unloadable-manifest test to guard against reintroduction rather than assert the defect. |
| 3 | `tests/fixtures/replay_corpus_baseline.json` | The v2 entry becomes `loadable: true` with its measured replay digest and a full `_history` note. **Manifest files untouched — all 7 `file_sha256` unchanged.** |
| 4 | `platform/time.py` | `known_by_datetime` resolves "today" in UTC, not the host's local zone; strips before defaulting so a blank as-of date means today. |
| 5 | `tests/test_point_in_time_boundary.py` | **New** — 6 tests pinning the boundary across five timezones, the fail-closed future-date branch, offset normalisation, and an AST guard against a local clock read returning. |
| 6 | `research/panels/phase_feature_contracts.py` | Imports `normalize_phase_market` from `analysis/fundamental/artifact_promotion.py` instead of redeclaring it. |
| 7 | `data/acquisition/us/market_data.py` | Imports `REGIME_FRED_SERIES` from `data/reference/benchmarks.py`; re-exported for existing callers. |
| 8 | `reporting/terminology.py` | Imports `FINANCIAL_SECTOR_TOKENS` from `contracts/factor_definitions.py`. |
| 9 | `.env.example`, `feeders/reddit.py` | Variable names corrected to what the code reads; `REDDIT_USER_AGENT` now actually read, default unchanged. |
| 10 | `analysis/fundamental/explanation_engine.py`, `research/models/calibrator.py`, `docs/ARCHITECTURE.md` | `utcnow()` → `utc_now()` preserving the exact stored string; two false doc claims corrected. |

**No new boundary violations introduced** — verified with my independent graph
(26 violating pairs before and after) and by the project's own baseline test,
which needed no regeneration.

---

## 16. Issues intentionally left unresolved

| Issue | Why not fixed here |
|---|---|
| Market axis in `pipeline/` (§13) | A design change, not a defect. Should be done when a third market is real, not speculatively. |
| `analysis/ → data/acquisition` injection (4 edges) | Changes a public default on the one path this environment cannot execute; 10 of its tests already fail for missing artifacts. Refactoring blind is worse than the debt. |
| `analysis/model_integrity.py` alias map | Changing it alters the fail-closed semantics of the model safety gate. Currently unreachable and fails safe. Needs an owner. |
| `StockOrchestratorState` split | Touches every node signature. Right change, wrong moment — do it alongside the chart node. |
| E2–E6 (the previous escalations) | Genuinely product and operational decisions. Unmoved and correctly identified. |
| `analysis/sentiment/config.py` import-time env reads | Touches the sentiment scoring path. |
| Two screener API generations | External contract plus a UI change. |
| Five stale `docs/` documents | Rewriting roadmap documents is not an audit's call; flagged instead. |

**E1 is the one escalation I reversed**, and I want that to be easy to review:
the escalation's stated reason was that a repair changes the emitted schema
version. It does not, and §12 shows the measurement. If the maintainer prefers
the manifest stay unloadable, reverting change #1 and #3 restores the previous
state exactly.

---

## 17. Remaining technical debt

Ordered by value-to-risk.

1. **Run the model path with artifacts present.** Still the highest-value action,
   named by both previous passes and unchanged. Ten failing tests, an entire
   inference contract verified only by argument, and the largest violation group
   all unblock together.
2. **Close `analysis/ → data/acquisition`** by injecting `MarketDataService` and
   the regime frame. Needs (1) first.
3. **Introduce `MarketProfile`** before a third market is attempted (§13).
4. **Split collaborators out of `StockOrchestratorState`** — best done with the
   chart node, since that adds fields anyway.
5. **Move the `feeds/` family to `data/ingestion/`.** `ExaNewsFeeder` plans,
   budgets and persists; only `web_search/exa.py` is transport. Closes 5 edges.
6. **A grep-based companion to the boundary test** for `import_module` string
   imports (§4).
7. **Document or retire the six unreferenced research tools** (~2,300 lines with
   working `main()`, no importer, no documentation). Unchanged from the previous
   pass; nobody can currently tell whether they are live.
8. **Reconcile the five stale roadmap documents** with the delivered tree, or
   mark them historical.
9. **Close E2–E6.**
10. **Consider a type checker** — 23 `Any` fields in the one inter-node contract
    is where it would pay first.

---

## 18. Final repository tree

```text
src/investment_research/
├── platform/            13 files    682 lines   [stdlib only]
│   └── settings/                                storage · runtime · india_provider · model_artifacts
├── contracts/           15 files  2,415 lines   [no I/O — enforced]
│                                                evidence · fundamentals · factor_definitions · regime
│                                                scoring · sentiment · ownership · reporting · market
│                                                metric_names · coverage · periods · narration · versions
├── data/               108 files 20,447 lines
│   ├── store/                                   SQLAlchemy models · repositories · alembic migrations
│   ├── reference/                               [no I/O — enforced] benchmarks · sectors · universes
│   ├── acquisition/                             india/ · us/ · feeds/feeders/ · web_search/
│   ├── projection/india/                        canonical rows → market-neutral contracts
│   ├── ingestion/                               bhavcopy/ · coordinator · scheduler · *_refresh
│   ├── snapshots/ · evidence/ · imports/ · ownership/
├── analysis/            57 files 11,432 lines
│   ├── fundamental/                             inference · ensemble · calibration · price_features
│   │                                            artifact_promotion · dimensions · score_engine · peers
│   ├── regime/ · sentiment/{cascade,fusion,narrative} · ownership/ · narration/
│   ├── capital_returns · valuation · long_term · model_integrity
│   └── chart/ macro/ risk/ portfolio/           [reserved — roadmap markers]
├── scoring/              6 files  1,832 lines   [contracts + platform only — HARD ENFORCED]
│                                                engine · rules · confidence · label_policy · labels
├── reporting/           10 files  5,455 lines   [no I/O — enforced]
│   └── render/                                  markdown · pdf_primitives · pdf_layout
├── pipeline/            23 files  3,361 lines
│   ├── assembly/                                config · inputs · model_features · ownership
│   │                                            evidence · artifacts · diagnostics
│   ├── nodes/                                   6 thin per-ticker wrappers
│   └── state · graph · runner · manifest · replay · metrics
├── interfaces/          21 files  1,679 lines
│   ├── cli/                                     9 modules → 9 console scripts
│   └── http/                                    app · schemas · worker · deps · routers/ (4)
├── research/            35 files 15,937 lines   [one-way — NOTHING BELOW IMPORTS IT]
│   └── models/ · panels/ · datasets/ · evaluation/ · diagnostics/ · backtesting/
├── api.py                                       stable alias for interfaces.http.app
└── __init__.py                                  lazy; runs configure_native_runtime() only

config/          model_safety.json · news_domain_policy.json · company_aliases.csv
runtime/         manifests/ (7, tracked) · decision_history.sqlite (tracked, deliberately)
tests/           ~100 modules, grouped by behavior; fixtures/ holds 4 protected baselines
docs/            ARCHITECTURE.md (living) + this audit + 3 migration records + 5 roadmap docs
```

**Measured: 291 modules · 732 internal edges · 0 import-time cycles ·
`pipeline.runner` closure 175 modules, 0 from `research/`.**

---

## 19. Final definition of done

The migration is done when all of the following hold. Current status marked.

| # | Criterion | Status |
|---|---|---|
| 1 | Nine layers exist and every module maps to exactly one | **Met** |
| 2 | Zero import-time cycles | **Met** (independently measured) |
| 3 | No runtime entry point loads `research/` | **Met** (measured by execution, 4 entry points) |
| 4 | `scoring/` reaches only `contracts` + `platform` | **Met** (hard-enforced) |
| 5 | `contracts/`, `reporting/`, `data/reference/` are I/O-free | **Met** (independently verified) |
| 6 | Every recorded violation carries a written, reviewed reason | **Met** |
| 7 | All 17 version constants unchanged by structural work | **Met** |
| 8 | Golden view + `phase0_baseline` byte-identical | **Met** |
| 9 | Every committed manifest loads and replays deterministically | **Met — as of this audit** (was 6/7) |
| 10 | The PIT boundary is host-independent | **Met — as of this audit** |
| 11 | All console scripts and HTTP routes resolve | **Met** (11/11, 12 routes, verified) |
| 12 | `ruff` clean with F401 enforced | **Met** |
| 13 | Documentation names only paths that exist | **Met for the handbooks**; 5 roadmap docs still stale |
| 14 | Zero compatibility shims | **Met** (110 → 0; `api.py` reclassified as a permanent alias) |
| 15 | **The model-scoring path executed at least once with artifacts present** | **NOT MET** — the one criterion no session has been able to satisfy |
| 16 | A warm-cache run making zero provider calls, verified | **NOT MET** — environment cannot |
| 17 | PDF render inspected visually | **NOT MET** — environment cannot |

**13 of 17 met. The three unmet criteria all have the same cause: this checkout
has no model artifacts, no populated India cache, and no rendering review.** They
are not architectural.

---

## 20. Is the repository ready for continued feature development?

**Yes — with one gate and one caution.**

The architecture supports feature work today. Boundaries are enforced rather than
described, the composition root is a single well-factored function, the research
boundary is the real thing, and the enforcement tests fail loudly when someone
tries to make them vacuous. Adding a provider, a model, a renderer, or the
roadmap's chart agent requires no structural change. That is a genuinely good
position, and the previous two passes earned it.

**The gate:** *before any feature work touches scoring or model behaviour*, run
the model path once with `artifacts/models/**` present. Three sessions have now
recorded this as the next step and none has been able to do it. Until it happens,
the inference contract — the thing that guarantees training and scoring cannot
diverge — is verified by argument only, and 10 tests are dark. Feature work that
does not touch scoring (reporting, ingestion, API, CLI) can proceed now.

**The caution:** do not treat the delivered documents as ground truth. Three of
their load-bearing claims were false when I checked them, and one of those false
claims (E1's "repairing it changes the schema version") was what kept a real
reproducibility defect open across two passes. The *code* is more trustworthy
than the *prose* about it in this repository — which is an unusual and slightly
uncomfortable thing to be able to say, and the reason §12's measurements are
quoted here rather than summarised.

**What I would not do:** a large restructuring. There is no case for one. The
remaining debt is four or five bounded, well-understood items, each independently
actionable, and none of them requires moving files again.

---

### Honest limits of this audit

- **The model-scoring path was not executed.** No artifacts. Everything in §6 is
  structural verification.
- **No warm-cache report run was made**, so "cache-first" is verified by reading
  call sites and by the ingestion-determinism test, not by observing zero
  sockets.
- **No PDF was rendered and inspected.** `reporting/render/` is 2,900 lines
  verified only by text assertions.
- **The India path was exercised against fixtures, not a populated store.**
- Two of my fixes are behaviour-affecting and are flagged as such: the PIT
  boundary change (hosts west of UTC) and the manifest digest change (one
  manifest becomes loadable). Both are one-commit reverts.
