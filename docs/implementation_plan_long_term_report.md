# Final Implementation Plan — Long-Term Research Pipeline

**Companion review:** `docs/history/report_quality_review_2026-08-12.md`  
**Audit date:** 2026-08-13  
**Repository baseline:** `7e6f6bd` (`main`)  
**Scope:** India first; US adopts the same contracts after the India release gates pass  
**Product decision:** present the current output as a **relative research scorecard** until returns-on-capital and valuation are implemented and validated

> **Path note (architecture restructure, Phase 0).** This document is an
> implementation record and its file paths describe the tree as it stood on
> 2026-08-13. The dated `phase*_2026-08-13.json` evidence files and the release
> acceptance PDF referenced below now live under
> `artifacts/release-evidence/2026-08-13/`; `tests/fixtures/` retains only the two
> true test fixtures. The evidence content is unchanged.

---

## 1. Executive decision

The technical pipeline now passes the implementation and validation work in Phases 0–8. It is
ready for controlled product acceptance, but it is **not yet authorised for public marketing**:
the post-backfill Phase 3 promotion review and final data-rights/product/compliance approval remain
organizational release gates.

There are two legitimate release points:

1. **Closed beta — relative research scorecard:** after Phases 0–5. Marketing language must say
   that the report ranks companies relative to a comparison universe and does not estimate fair
   value.
2. **Public launch — long-term research report:** after Phases 6–8. This requires returns on
   capital, a separately versioned valuation verdict, scenarios, operational SLOs, and a final
   compliance/data-rights review.

Do not market percentile-derived score bands as BUY/HOLD/AVOID. Even after valuation is added,
retain the research-only/non-personalised-advice disclosure.

---

## 2. Current-state audit

The original plan was directionally strong, but several tasks were based on incomplete or stale
assumptions. The implementation should start from this audited state.

| Area | Audited state | Planning consequence |
|---|---|---|
| Test baseline | 77 test files; 645 tests collected. The focused report/scoring/data audit passed 80 tests and 16 subtests. A full arbitrary-working-directory run exposed one model-artifact path failure. | Phase 0 records the supported test command and Phase 4 fixes CWD-independent artifact resolution. |
| Peer-universe merge | `fundamental_node.py` already merges `fundamental_peer_snapshots` with requested snapshots. | Do not rebuild the merge. Fix its data source, coverage, and grouping semantics. |
| Actual India peer coverage | The legacy snapshot cache contains only 18 distinct India tickers; the reviewed run carried 15 cached peers and scored the three requested stocks against a fallback group of 10. | The claim that a full NSE peer universe is already available is false. A scheduled materialisation/refresh path is required. |
| Market fallback bug | `score_engine.py` assigns large sectors to sector groups first, so the `market` fallback contains only stocks from thin sectors. It is not the full market. | Phase 2 separates a stock's selected group from the membership of the reference group. |
| India sector metadata | The normalized symbol store has sector values for 500 of 4,018 active rows; the three reviewed stocks reached the adapter as `UNKNOWN`. | Define a supported launch universe and measure sector coverage against that universe, not historical/delisted rows. |
| Sector taxonomy | `datasetBuilder.py` already has `INDIA_SECTOR_ALIASES` and `canonicalize_india_sector`. | Extract and reuse one lightweight runtime taxonomy; do not create a second GICS-like taxonomy. |
| Interim overlay | `build_interim_overlay()` and its tests exist in the generic ingestion path, but `IndiaFundamentalAdapter` constructs annual-only snapshots directly. | Wire the existing overlay into the normalized India adapter rather than building a new overlay. |
| News entity filtering | EXA already performs alias/entity matching. `IndiaStoredEvidenceFeeder` marks stored IndianAPI news as resolved without an equivalent entity gate. | Fix the stored India path and preserve EXA's existing gate. |
| Promoter pledging | Ingest, PIT storage, overlay logic, and bounded score penalties already exist. | Phase 8 exposes the existing evidence; only missing governance fields need new ingestion. |
| Price/history | PIT-safe India price history and Nifty index storage exist; the PDF renders a chart but no facts. | Build a shared price-facts view and reuse stored frames instead of adding another provider. |
| Confidence weights | Weighted evidence components sum to 1.00; ownership is explicitly a 0.05 bonus and the result is capped. | Disclose `base + bonus` and version threshold changes; do not describe this as an accidental 1.05 weighted scale. |
| Scoring versioning | Manifests carry `SCORE_POLICY_VERSION`, `CONFIDENCE_POLICY_VERSION`, and `LABEL_POLICY_VERSION`. `expected_scoring_digest` is generated from each canonical scoring payload. | Bump the relevant policy constant and regenerate fixtures/manifests. Do not manually “refresh” a static digest. |
| Revenue acceleration | The feature is the difference between two annual growth rates. It is formatted as a percent, although its natural unit is percentage points. | Correct the unit and validate the factor. With small rank groups, 1st/99th winsorisation is ineffective and is not the primary fix. |
| User-facing score labels | `combined_score` starts from peer ranks but also includes news, regime, ownership, caps, and label stability. | “Top 20%” and “upper half” are not exact descriptions of the published score. Use neutral score-band wording. |

---

## 3. Non-negotiable contracts

| ID | Contract |
|---|---|
| C1 | Presentation-only changes must leave `combined_score`, published labels, canonical scoring payloads, and replay digests unchanged. |
| C2 | Every scoring or confidence-policy change bumps the relevant manifest policy version. Schema versions change only when the serialized contract changes. |
| C3 | New analytical factors ship **display-only and off by default for scoring** until PIT coverage, unit tests, and walk-forward validation pass. |
| C4 | No number reaches a report without a unit, provenance, plausibility/validity status, `as_of` date, and a `not available` path. |
| C5 | Extend `FundamentalSnapshot.field_provenance`; do not create an unconnected provenance system. |
| C6 | Retail, analyst, API, and future UI surfaces use the same typed view models. Renderers decide how much detail to show. |
| C7 | Missing evidence is never converted to zero, and a ticker with no defensible score or valuation is reported as unavailable—not as a weak company. |
| C8 | Historical/as-of runs may use only evidence and classifications knowable by that date. Current membership or sector metadata must not leak into historical replay. |
| C9 | The on-demand report path should be cache-first. Provider refresh, peer-universe maintenance, and expensive document extraction belong in scheduled jobs. |
| C10 | The research-only and non-personalised-advice disclosure remains in every release tier. |

---

## 4. Phase summary

| Phase | Outcome | Score movement | Effort | Required before |
|---|---|---:|---:|---|
| 0 | Baseline, replay/golden harness, version and performance contracts | No | 2–3 days | Any implementation |
| 1 | Truthful, readable, compact report | No | 1 sprint | Any external preview |
| 2 | Correct India sectors, peers, news relevance, and interim statements | Yes, through corrected inputs | 1.5–2 sprints | Any external preview |
| 3 | Stable scoring, evidence, and label policy | Yes | 1 sprint | Any external preview |
| 4 | Efficient and reliable on-demand pipeline | No intended score change | 1 sprint | Any marketing |
| 5 | Business, price, benchmark, and trend completeness | No intended score change | 1 sprint | Closed beta scorecard |
| 6 | ROIC, reinvestment, and capital allocation | Display first | 1.5 sprints | Long-term research claim |
| 7 | Reverse DCF, fair-value range, and valuation verdict | Separate verdict | 2 sprints | Long-term research claim |
| 8 | Moat proxy, governance, scenarios, final narrative and launch validation | Display first | 1 sprint | Public launch |

---

## Phase 0 — Freeze the baseline and release contracts

**Goal:** make every later score, report, and performance change attributable.  
**Risk:** low. **Blocks:** all other phases.

### Work

1. Add a sanitized, deterministic India long-term replay fixture covering:
   - a non-financial company with a thin/fallback peer set;
   - a financial company whose sector-specific metric exclusions apply;
   - a ticker with missing news or price history;
   - one unscored ticker.
2. Add `tests/test_report_golden.py`:
   - replay fixture → `RetailRunView.to_dict()` golden output;
   - `build_retail_report_view(state)` does not mutate state;
   - presentation values reconcile to `combined_recommendations`;
   - retail and analyst audiences produce identical scores and labels.
3. Add explicit policy/version ownership:
   - retain `SCORE_POLICY_VERSION` for combiner rules;
   - add a fundamental-rank policy version if fundamental scoring changes cannot be represented clearly by the combiner version;
   - bump `CONFIDENCE_POLICY_VERSION` only for evidence/threshold changes;
   - add a report/view-model version for serialized presentation contract changes.
4. Record the baseline suite, fixture hashes, report page counts, and score/label outputs.
5. Add stage timing and resource counters to the baseline run: ingestion, fundamentals, model,
   sentiment, regime, combiner, view build, PDF render, total time, provider calls, cache hits,
   sources screened, sources used, and peak memory where available.

### Exit criteria

- [x] The supported test command runs from the repository root and from an arbitrary working directory.
- [x] Replaying the same fixture twice produces identical canonical scoring and report-view digests.
- [x] A presentation-only fixture edit cannot silently alter a score.
- [x] Baseline latency, provider-call count, cache-hit count, page count, and artifact sizes are recorded in a machine-readable file.

**Completed 2026-08-13.** Validation: 649 passed, 3 skipped, and 31 subtests passed
from an arbitrary working directory; the deterministic fixture and measured PDF baseline are stored
under `tests/fixtures/`.

---

## Phase 1 — Report truthfulness and readability

**Goal:** remove contradictions and misleading wording without changing any score.  
**Risk:** low. **Depends on:** Phase 0.

### 1.1 Direction-aware peer text

Extend `MetricView` with raw/formatted company value, peer median, peer count, model direction,
absolute-health note, plausibility note, and caveat.

Use wording such as:

> Company 3.0% vs peer median 13.0%. The ranking model rewards lower values for this factor;
> rapid asset growth still needs to be supported by improving profit and cash flow.

This is more accurate than saying “lower is better” for metrics such as asset growth or capex
intensity, where the model has a direction but the economic interpretation is conditional.

### 1.2 Absolute versus relative health

Add a presentation-only `health_bands.py`. A peer-relative positive may not become an unqualified
strength when the absolute value is unhealthy. The same metric key may not appear as both a bare
strength and a caution.

### 1.3 Metric validity and units in the report

- Render revenue acceleration as a **percentage-point change in growth**, not an ordinary percent.
- Values outside a reviewed display plausibility range receive a note and cannot be headline
  callouts.
- This phase does not change metric eligibility or score contributions.

### 1.4 Evidence language and non-actionable labels

- Rename user-facing confidence to **Evidence: Strong / Adequate / Thin / Insufficient** while
  leaving the confidence policy unchanged until Phase 3.
- Always show evidence sufficiency and agreement numerically.
- Replace BUY/HOLD/AVOID presentation with neutral score bands, for example:
  `Highest score band`, `Upper-middle score band`, `Lower-middle score band`, `Lowest score band`.
- Add: “This relative research score includes financial, recent-news, market, and ownership inputs.
  It is not an estimate of fair value or a personalised recommendation.”
- Keep internal labels unchanged for replay and label-history compatibility.

### 1.5 Source and layout hygiene

- Show `items screened` separately from `items used in scoring`.
- In the retail report, link only `http(s)` sources actually used in the narrative or score.
- In the analyst appendix, retain internal provenance separately and label non-clickable identifiers
  as internal references—not URLs.
- Deduplicate stories, round raw floats, cap source rows, remove blank/disclaimer-only pages, and
  eliminate repeated boundary text.
- Target for a three-stock run: retail report no more than 8 pages; analyst report about 18–24 pages.

### Tests and exit criteria

- [x] All presentation-only digest and score-invariance tests pass.
- [x] No peer comparison can be read in the opposite direction.
- [x] No unhealthy or implausible value is an unqualified strength.
- [x] No user-facing score label contains buy, sell, hold, or avoid.
- [x] No clickable source uses a non-HTTP scheme.
- [x] No page contains only a disclaimer.

**Completed 2026-08-13.** Validation: the Phase 1 truthfulness/PDF gate passed 39
tests; the full regression suite passed 658 tests, skipped 3, and passed 31 subtests. The
canonical scoring digest remained `b1171b2c…ba38`; the intentionally changed presentation contract
is versioned as `retail-view-v2`.

---

## Phase 2 — India input integrity: sectors, peers, relevance, freshness

**Goal:** make the data entering scoring comparable, current, and company-specific.  
**Risk:** high because corrected inputs move ranks. **Depends on:** Phase 0; Phase 1 may run in parallel.

### 2.1 One India sector taxonomy

Extract `INDIA_SECTOR_ALIASES` and `canonicalize_india_sector()` from the training builder into a
lightweight runtime module used by ingestion, adapters, live feature construction, and reports.

Resolution order for current reports:

1. PIT symbol/membership sector from the normalized store;
2. provider `mgSector` / `sector` after canonicalization;
3. reviewed `mgIndustry` / industry → canonical-sector mapping;
4. `Sector not classified`.

Never map current metadata into a historical run unless its availability date is on or before the
decision date. Never emit literal `UNKNOWN` to a user-facing field.

### 2.2 Fix peer-reference semantics

Refactor `score_engine.py` so group selection and reference membership are separate:

- a sector group contains all eligible same-market, same-sector rows;
- a market fallback contains **all eligible rows in that market**, including stocks that themselves
  qualify for sector scoring;
- group membership is order-invariant and deduplicated by ticker/as-of.

Add an explicit quality state:

| Peer quality | Condition | Allowed output |
|---|---|---|
| `sector_robust` | at least 15 usable same-sector peers | all validated dimensions |
| `sector_thin` | 5–14 usable same-sector peers | no valuation rank; evidence penalty |
| `market_fallback` | fewer than 5 same-sector peers | no valuation rank; evidence capped; clearly described as broad-market screening |
| `insufficient` | fewer than 10 usable market references | no comparative score |

### 2.3 Build the peer data path that the merge expects

The merge code exists, but the legacy snapshot cache is too small and is separate from the
normalized India store.

1. Define the supported launch universe explicitly. Start with current Nifty 500 constituents for
   current-date reports; historical reports remain limited to dates with PIT membership evidence.
2. Add a scheduled materializer that projects normalized India financial records into
   `FundamentalSnapshot` rows or lets the scorer read the normalized repository through one adapter.
3. Refresh peers outside the user request path and record per-sector eligible counts/freshness.
4. Fail closed or downgrade the report when peer freshness or count is below the table above.

Coverage gates are measured against the supported launch universe:

- at least 95% have a classified canonical sector;
- at least 90% have an eligible, fresh fundamental snapshot;
- every externally supported ticker has either a robust/thin sector group or an explicit
  broad-market/insufficient disclosure.

### 2.4 Apply the existing interim overlay to India

Reuse `build_interim_overlay()` inside `IndiaFundamentalAdapter`; do not maintain two calculation
implementations. Preserve annual and interim provenance, effective period, statement basis, and
freshness. A partial TTM remains unavailable rather than annualized.

### 2.5 Entity relevance on stored India news

Run stored IndianAPI news through the alias/entity matcher before it becomes an `IngestedSignal`.
Market wraps and listicles in which the company is merely mentioned are dropped or assigned low
salience; company filings and results receive higher credibility/conviction. Record discard reasons.

### Exit criteria

- [x] The reviewed three-stock fixture resolves real sectors or an explicit unclassified state.
- [x] A market fallback includes robust-sector stocks as references and is input-order invariant.
- [x] Valuation is never ranked across a market fallback or thin group.
- [x] India interim results are applied when fresher and sufficiently complete.
- [x] Index-level headlines cannot become company sentiment evidence.
- [x] Supported-universe sector, snapshot, peer-count, and freshness coverage reports pass.

**Completed 2026-08-13.** The Phase 2 contract tests pass, the cache-only `peer-refresh` operation
is available, and the production Nifty 500 gate passes with 500/500 classified sectors and 462/500
eligible fresh fundamental snapshots (92.4% versus the 90% minimum). Peer quality is explicit for
every constituent: 417 `sector_robust`, 42 `sector_thin`, 3 `market_fallback`, and 38
`insufficient`. The machine-readable result is
`tests/fixtures/phase2_india_coverage_2026-08-13.json`. Validation: the focused Phase 2/report gate
passed 26 tests; the full regression suite passed 672 tests, skipped 3, and passed 31 subtests.

---

## Phase 3 — Scoring, evidence, and stability policy

**Goal:** make rank changes statistically and semantically defensible.  
**Risk:** high. **Depends on:** Phase 2.

### 3.1 Tie-aware, order-invariant ranks

Replace positional tie-breaking with deterministic midranks. Identical values must receive the same
score regardless of ticker ordering. Report deciles/bands rather than false point precision when
the group is small.

### 3.2 Validate factor semantics before clipping

For `revenue_acceleration` and other ratio-like metrics:

1. verify calculation, unit, minimum denominator/base, and annual-series order;
2. measure the PIT historical distribution by sector;
3. mark invalid/small-base observations unavailable for that metric;
4. use robust clipping only when a sufficiently large reference group makes the chosen quantiles
   meaningful;
5. test whether the factor improves walk-forward rank IC before retaining its score weight.

Rank scoring is already largely magnitude-insensitive, so 1st/99th winsorisation over ten peers is
not an adequate fix. If a factor cannot pass the validation gate, remove it from scoring and keep a
descriptive, caveated trend only.

### 3.3 Dimension suppression and reweighting

Suppress invalid dimensions from the usable set and renormalize remaining weights to exactly 1.00.
Persist the suppression reason and report it in score attribution. Do not silently convert a
missing valuation dimension to zero.

### 3.4 Sentiment policy after relevance is fixed

Replace the ±0.35 cliff with a continuous, bounded ramp only after Phase 2.5 passes. Keep recent
news a small modifier for the long-term horizon, and explain a zero adjustment dynamically.
Validate label churn and continuity across the full score range.

### 3.5 Evidence policy

- Keep the weighted base at 1.00 and ownership as a visibly identified bonus, or remove the bonus;
  do not mix the two in presentation.
- Recommended thresholds: Strong at evidence ≥0.80 and agreement ≥0.60; very strong evidence may
  be shown only at evidence ≥0.90 and agreement ≥0.80.
- Evidence labels describe completeness/agreement, never forecast accuracy.

### Versioning and promotion gate

- Bump the fundamental/score policy version for rank, factor, dimension, or sentiment changes.
- Bump `CONFIDENCE_POLICY_VERSION` for evidence thresholds/weights.
- Regenerate sanitized golden fixtures and new manifests; `expected_scoring_digest` is generated by
  the manifest builder.
- Produce a before/after score-delta and label-churn report for the supported universe.
- Manual review is mandatory if more than 20% of supported tickers change public score band or if
  any change cannot be traced to a documented policy/input correction.

### Exit criteria

- [x] Ties and input ordering cannot change relative scores.
- [x] All metric units and eligibility rules are tested.
- [x] Suppressed dimensions are disclosed and weights reconcile exactly.
- [x] Sentiment adjustment is continuous, bounded, entity-relevant, and small for long-term runs.
- [x] Walk-forward validation shows no material degradation in rank IC or downside separation.
- [x] Replay, label stability, score attribution, and manifest compatibility tests pass.

**Completed 2026-08-13.** Fundamental ranks now use deterministic midranks, annual series are
ordered newest-to-oldest, invalid dimensions are suppressed with exact reweighting, and revenue
acceleration is display-only after the PIT panel exposed only 37 labelled observations. The
six-period India walk-forward gate improved mean rank IC from `0.07364` to `0.07491` and mean
top-minus-bottom excess return from `0.04897` to `0.04998`, with downside separation inside the
materiality budget. The supported-universe audit found 265/500 public-band changes (53.0%),
triggering mandatory manual review; every delta reconciled to the documented chronology and
versioned scoring corrections, and the 25 largest changes were reviewed. Validation: 681 tests
passed, 3 skipped, and 31 subtests passed. Audit artifacts are
`tests/fixtures/phase3_score_delta_2026-08-13.json` and
`tests/fixtures/phase3_walk_forward_validation_2026-08-13.json`.

**Period-semantics revalidation:** after the 462-snapshot fresh backfill, the India adapter was
corrected so provider `interim` rows no longer enter annual histories. All 500 supported names were
recomputed against both the fresh store with superseded semantics and the corrected store. There
were 466 score changes and 201 public-band changes (40.2%): 274 were dominated by the annual/interim
correction and 192 by the fresh backfill. All changes reconciled, no interim period leaked into an
annual series, and the walk-forward metrics were unchanged. The manual promotion-review trigger
therefore remains active. Artifact:
`tests/fixtures/phase3_period_semantics_revalidation_2026-08-13.json`.

---

## Phase 4 — Pipeline efficiency and operational reliability

**Goal:** make the report fast, cache-first, observable, and recoverable before marketing creates load.  
**Risk:** medium. **Depends on:** Phases 0 and 2.

### Work

1. Move peer refresh, company-document extraction, and provider enrichment to scheduled jobs.
2. Reuse one PIT price frame for model features, price facts, and charts; do not fetch the same
   ticker/history independently in each stage.
3. Aggregate existing ingestion/news counters into the run manifest and API status: provider calls,
   cache hits, rejected evidence, cost, stale reads, and stage timings.
4. Resolve artifact paths relative to the artifact bundle/worktree, not the process CWD. Add a test
   that scores both India models from an arbitrary working directory.
5. Add per-ticker failure isolation. One missing chart, article, or company snapshot must not abort
   otherwise valid tickers.
6. Keep cache-only and replay modes network-proof; fail tests if any connector is called.
7. Add bounded retries, timeouts, circuit-breaker diagnostics, and stale-but-labeled cache fallback
   for non-critical presentation data.

### Initial service objectives

These are launch budgets; Phase 0 supplies the measured baseline and may tighten them.

| Measure | Launch objective |
|---|---|
| Three-ticker warm-cache report | p95 ≤ 30 seconds |
| PDF rendering portion | p95 ≤ 10 seconds |
| Provider calls during warm-cache report | 0 |
| Replay determinism | 100% identical scoring digest |
| Partial ticker failure | successful tickers still render; failed ticker is explicit |
| Retail/analyst score parity | 100% |
| Report job timeout | never the normal completion path |

### Exit criteria

- [x] Load test meets the SLO table for repeated three- and ten-ticker runs.
- [x] Provider call/cost and cache-hit metrics are visible per run.
- [x] Arbitrary-CWD model and report tests pass.
- [x] Cache-only integration tests prove zero network calls.
- [x] Backup/restore and manifest replay smoke tests pass on the release database.

**Completed 2026-08-13.** On-demand CLI/API/library entrypoints are cache-first by default, while
live refresh requires explicit opt-in and scheduled peer materialisation remains separate. Stored
PIT price frames are reused by model features and report charts; run metrics expose provider calls,
cache hits, stale/failed reads, rejected evidence, cost status, price-frame reuse, and stage timing.
IndianAPI has bounded retry/timeout behavior plus circuit-open diagnostics, and per-ticker/report
failures degrade independently. Repeated immutable-replay p95 was `166.94 ms` total / `159.08 ms`
PDF for three tickers and `477.48 ms` / `466.33 ms` for ten tickers, with zero provider calls and
stable scoring digests. An online backup and restore of the 1,990,189,056-byte release SQLite
database passed `quick_check=ok` and exact counts for 4,256,825 price bars, 20,271 financial
periods, 501 company snapshots, and 4,107 announcements. Validation: 687 tests passed, 3 skipped,
and 31 subtests passed. Artifacts are `tests/fixtures/phase4_operational_slo_2026-08-13.json` and
`tests/fixtures/phase4_release_db_backup_restore_2026-08-13.json`.

---

## Phase 5 — Complete the research scorecard

**Goal:** answer the factual questions already promised by the report headings.  
**Risk:** medium. **Depends on:** Phases 1, 2, and 4.

### 5.1 Price and benchmark facts

Add `PriceFactsView` with last price, market cap, 52-week range, 1y/3y/5y return, Nifty 50 return,
excess return, drawdown from the five-year high, price basis, and as-of date.

- Use adjusted prices only when adjustment coverage is complete.
- If only raw close is available, label it and avoid claiming total return.
- Read Nifty history from the PIT market repository; extend the lookback beyond the current regime
  window for 3y/5y comparisons.
- Reuse the same frames for facts and charts.

### 5.2 Sourced business description and revenue mix

Expose useful fields already present in stored company profiles. Add annual-report/exchange parsing
only for missing business description, segments, and revenue mix. Every sentence/table row carries
source and period provenance. If absent, say so briefly; never print internal sourcing policy.

### 5.3 Numeric financial trends

Promote the existing appendix chart into a 5–10 year table for revenue, operating/EBITDA margin,
net income, free cash flow, debt/equity, and ROE. Preserve currency/scale and show gaps rather than
interpolating them.

### 5.4 Recent developments

Show only entity-relevant filings/news, source links, and dates. Mark the section: “Recent
developments provide context and are a bounded modifier; they do not replace the long-term
financial and valuation analysis.”

### Closed-beta gate

The product may enter a closed beta only when Phases 0–5 pass. It must be named and marketed as a
**relative research scorecard**, with the supported universe and missing valuation limitation
prominent.

### Phase 5 exit criteria

- [x] Price facts select fully covered adjusted close or visibly fall back to raw close.
- [x] Stored PIT company descriptions and any numeric revenue-mix rows retain source/period provenance.
- [x] The report exposes up to ten annual trend rows and preserves missing values.
- [x] Recent developments are entity-scoped, dated, sourced, and labelled as a bounded modifier.
- [x] Score and label outputs are unchanged by presentation evidence; manifest replay preserves the view inputs.
- [x] The three-stock retail scorecard remains within the eight-page budget.

**Completed 2026-08-13.** The cache-only release-data validation produced multi-year stock-price
histories and seven valid annual financial rows for TCS and Reliance, sourced descriptions for both,
zero provider calls, and a stable relative score. The PIT Nifty 50 store currently supports the
one-year comparison only (350
daily bars from 2025-03-10); three- and five-year benchmark/excess returns are therefore printed as
unavailable rather than inferred. HDFC Bank remains independently unscored because its stored
financial input does not pass the scoring eligibility gate. Validation: 32 focused tests passed;
the full suite collected 694 tests, passed 691, skipped 3, and passed 31 subtests. The machine-readable
artifact is `tests/fixtures/phase5_scorecard_validation_2026-08-13.json`.

---

## Phase 6 — Returns on capital and reinvestment

**Goal:** determine whether the business creates value with deployed capital.  
**Risk:** medium-high. **Depends on:** Phases 2, 3, and 5.

### Data and calculations

Add PIT annual series for tax provision, pre-tax income, and gross profit. Compute in a dedicated,
unit-tested module:

- NOPAT and effective-tax-rate provenance;
- average invested capital (`debt + equity − excess cash`), with negative/zero guards;
- 5–10 year ROIC and stability;
- sector cost-of-capital **range**, not a false-precision point estimate;
- ROIC–WACC spread range;
- reinvestment rate and implied sustainable growth;
- five-year capital allocation: capex, acquisitions when sourced, dividends, buybacks, issuance,
  and debt reduction.

Use an explicit statutory-tax fallback only with provenance and a visible note. WACC assumptions
must be versioned and sourced; sector bands must not alone create an investment verdict.

### Promotion

Ship behind `enable_capital_returns` as display-only. Add ROIC to scoring only after PIT coverage,
hand-calculated fixtures, sector sanity review, and walk-forward validation pass.

### Exit criteria

- [x] Hand-calculated fixtures reconcile NOPAT, invested capital, ROIC, and reinvestment.
- [x] Negative invested capital, missing tax, financial-sector balance sheets, and incomplete years
  degrade safely.
- [x] Every fallback is visible in provenance and the report.
- [x] Flag-off mode leaves scores and replay digests unchanged.

**Completed and period-semantics revalidated 2026-08-13.** `capital-returns-v1` is display-only behind
`enable_capital_returns`. Annual reported tax/pre-tax/gross-profit series are now normalized across
the India, yfinance, FMP, and authorized-import paths. The calculator reconciles NOPAT, average
invested capital, ROIC, stability, a sourced/versioned sector WACC range, reinvestment, sustainable
growth, and five-year capital allocation. It refuses industrial ROIC for financial-sector balance
sheets and for missing/non-positive invested capital. On corrected release data, TCS has six usable
ROIC years and a 42.24% average, Reliance has six and 7.32%, CESC has six and 9.30%, while HDFC Bank
is explicitly not applicable. Validation: 19 focused tests passed; the final full suite collected
712 tests, passed 709, skipped 3, and passed 31 subtests. Artifact:
`tests/fixtures/phase6_capital_returns_validation_2026-08-13.json`.

---

## Phase 7 — Valuation and margin of safety

**Goal:** compare market expectations and price with a defensible value range.  
**Risk:** high. **Depends on:** Phase 6.

### 7.1 Reverse DCF first

Estimate the growth/margin assumptions implied by the current enterprise/equity value. Compare
them with historical FCF growth and Phase 6 sustainable growth. Refuse the calculation for
negative, structurally unstable, or inadequately sourced FCF.

### 7.2 Scenario range

Use documented bear/base/bull assumptions and sensitivity tables. The evidence score and ROIC/FCF
stability widen the uncertainty range; they do not mechanically certify accuracy.

### 7.3 Separate valuation verdict

Keep `combined_score` as the relative research score. Add a separately versioned
`valuation_verdict` and `valuation_policy_version`. Suggested public vocabulary is
`Attractive with margin of safety / Near fair value / Demanding / Valuation unavailable`, not the
internal rank labels.

The verdict must reconcile price, fair-value range, required uncertainty discount, and as-of date.
It remains research information, not personalised advice.

### Exit criteria

- [x] Reverse-DCF and scenario fixtures reconcile to independent calculations.
- [x] Implied growth is monotonic with price; value ranges respond correctly to discount rates,
  margins, growth, and evidence quality.
- [x] Negative/unstable FCF and financial-sector cases fail closed or use a separately validated
  method.
- [x] Valuation verdict and relative score are independent, versioned, and replayable.

**Completed 2026-08-13.** `valuation-v1` is a display-only, separately versioned verdict behind
`enable_valuation`; flag-on views use `retail-view-v5`. Reverse-DCF, bear/base/bull scenarios and a
3x3 sensitivity grid reconcile in independent fixtures, respond monotonically to value/growth/rate
changes, and widen when evidence is thin. Negative or unstable FCF fails closed, and the industrial
method is not applied to financial-sector balance sheets. On release data, TCS is `Near fair value`
with current price `2452.70`, base fair value `2055.13`, range `918.67–4871.51`, and implied growth
`10.64%`; the report discloses that its annual FCF series is derived from operating cash flow less
absolute capex. CESC is `Demanding`; Reliance is unavailable under the FCF-stability guard; HDFC Bank
is not applicable. Artifact: `tests/fixtures/phase7_valuation_validation_2026-08-13.json`.

---

## Phase 8 — Thesis, governance, moat proxy, and final narrative

**Goal:** complete the professional reasoning chain and pass the public-launch gate.  
**Risk:** medium. **Depends on:** Phases 6 and 7.

### Work

1. **Quantitative moat proxy:** use ROIC level/stability, margin persistence, market-share evidence
   where sourced, and capex intensity. Label it a proxy, never an analyst judgement.
2. **India governance:** expose existing promoter holding/pledge trends and filed deal evidence.
   Add related-party transaction data only after a PIT source and parser are available. Unvalidated
   promoter-holding direction remains disclosed but unscored.
3. **Thesis and scenarios:** bull/base/bear cases tied to 2–3 measurable drivers; include “what would
   prove this wrong.”
4. **Final report structure:** 
   1. research score + valuation verdict + one-line thesis;
   2. business, revenue mix, price and benchmark performance;
   3. industry position and moat proxy;
   4. returns on capital and reinvestment;
   5. financial health and trends;
   6. valuation and sensitivities;
   7. thesis-breaking risks and governance;
   8. recent developments;
   9. score/evidence reconciliation;
   10. sources and disclosures.
5. Give each analytical section its own evidence/availability status instead of letting thin news
   coverage make a well-sourced financial section appear weak.

### Public-launch gate

- [x] Phases 0–8 technical exit criteria pass on the supported India universe.
- [x] A representative acceptance set covers financials, utilities, energy, cyclicals, IT,
  consumer, negative-FCF, recent IPO/short history, stale data, missing news, and unscored cases.
- [x] No report contains contradictory claims, unsourced facts, actionable rank labels, broken
  links, internal URIs presented as links, or undisclosed fallbacks.
- [x] Performance SLOs pass under expected launch concurrency.
- [x] Model cards, scoring/valuation policy versions, data freshness limits, supported-universe
  coverage, and known limitations are published.
- [ ] The model/product owner signs off the Phase 3 post-backfill promotion review triggered by the
  40.2% public-band change rate.
- [ ] Data licensing, source-display rights, disclosures, and marketing claims receive final
  product/compliance review.

**Technical implementation completed 2026-08-13.** `long-term-analysis-v1` and `retail-view-v6`
add a quantitative moat proxy, filed governance evidence, 2–3 measurable thesis drivers,
bull/base/bear cases, falsifiers, and an independent availability ledger for all ten report
sections. The cache-only acceptance set requested eight representative names, rendered six scored
reports, identified HDFC Bank and ABLBL as unscored, made zero provider calls, and passed all
automated content gates in `13.74 s` total with a `0.39 s` PDF render. The 25-page PDF was rendered
to images and inspected for page breaks, tables, clipping, links and footers. Seven Phase 8 tests
passed; the final full suite passed 709 tests, skipped 3, and passed 31 subtests. Evidence:
`tests/fixtures/phase8_release_acceptance_2026-08-13.json`; policy/limitations:
`docs/long_term_report_release_policy.md`.

The initial per-instance concurrency contract is two simultaneous three-stock reports. Across two
waves, all four reports rendered with zero provider calls; p95 total duration was `12.15 s`, p95 PDF
render was `0.43 s`, and p95 wave wall-time was `12.13 s`, within the 30-second/10-second budgets.
Artifact: `tests/fixtures/phase8_launch_concurrency_2026-08-13.json`.

The technical phase is complete. Public launch remains blocked by the two unchecked organizational
gates: Phase 3 promotion sign-off and final product/compliance/data-rights approval.

---

## 5. Dependency and release sequence

```text
Phase 0  baseline + contracts
  ├── Phase 1  presentation truth (no score change)
  └── Phase 2  India inputs: sector / peer / news / interim
         └── Phase 3  scoring + evidence policy

Phase 1 + Phase 2 ──> Phase 4  efficiency + reliability
Phase 1 + Phase 2 + Phase 4 ──> Phase 5  complete scorecard
                                      │
                                      └── CLOSED BETA

Phase 3 + Phase 5 ──> Phase 6  ROIC + reinvestment
Phase 6 ──> Phase 7  valuation
Phase 6 + Phase 7 ──> Phase 8  thesis + final structure
                                      │
                                      └── PUBLIC LAUNCH
```

**Critical path before any marketing:** 0 → 2 → 4, with Phase 1 completed before external output.  
**Critical path for a genuine long-term research claim:** 0 → 2 → 3 → 4 → 5 → 6 → 7 → 8.

---

## 6. Test and validation matrix

| Phase | Required validation |
|---|---|
| 0 | golden/replay, state immutability, audience invariance, baseline performance |
| 1 | direction wording, absolute-vs-relative, unit formatting, source schemes, page QA |
| 2 | sector PIT mapping, taxonomy parity, true market fallback, peer coverage, India interim overlay, stored-news entity gate |
| 3 | tie/order invariance, metric eligibility, dimension reweighting, sentiment continuity, confidence thresholds, score delta/churn, walk-forward evaluation |
| 4 | arbitrary CWD, zero-network cache/replay, stage timings, load/SLO, partial failures, backup/restore |
| 5 | adjusted-price facts, benchmark alignment, sourced description, trend-table gaps, unavailable paths |
| 6 | hand-calculated ROIC/NOPAT/IC, WACC-band assumptions, capital allocation, flag-off invariance |
| 7 | reverse-DCF math, monotonicity/sensitivity, negative-FCF guards, independent valuation verdict |
| 8 | moat/governance provenance, scenario reconciliation, section evidence badges, render-and-review acceptance set |

For PDF phases, automated text assertions are necessary but insufficient. Render the representative
acceptance set to images/PDF, inspect page breaks, tables, clipped text, chart labels, links, and
retail/analyst page budgets before promotion.

---

## 7. Risk register

| Risk | Likelihood | Mitigation |
|---|---|---|
| Correct peer groups cause large score/label churn | High | Version policy; full supported-universe delta report; manual review above the 20% band-change trigger. |
| Sector mappings drift between training and runtime | High | One shared taxonomy module and parity tests; PIT availability checks. |
| Peer refresh cost/latency moves onto the request path | High | Scheduled materialisation, cache-first reports, provider-call SLO of zero for warm runs. |
| Small peer groups create false precision | High | Robust/thin/fallback states, deciles/bands, valuation suppression, insufficient-score gate. |
| Factor clipping hides a bad definition | Medium | Validate unit/base/distribution first; remove unvalidated factors rather than cosmetically clipping them. |
| WACC or DCF looks more precise than the evidence | High | Ranges, sensitivities, versioned assumptions, hard unavailable paths, visible provenance. |
| Current membership leaks into historical reports | High | PIT classification contract and tests; limit historical support where membership evidence is missing. |
| External source/licensing terms conflict with marketing display | Medium | Source-rights inventory and compliance sign-off before public launch. |
| Report grows back into an appendix dump | Medium | Separate retail/analyst budgets, source caps, render QA, section-level evidence. |
| New factors silently alter existing score semantics | Medium | Display-only flags, policy versions, independent valuation verdict, replay regression tests. |

---

## 8. Definition of done

For every supported ticker, the system either answers or explicitly marks unavailable—with source,
period, and confidence status—the following:

1. What does the company do, and how has its share performed against the appropriate benchmark?
2. Which comparison universe was used, why is it comparable, and how large/fresh is it?
3. Are the financial statements current, and were interim results applied correctly?
4. Does the business earn more on invested capital than its estimated cost of capital?
5. Can it reinvest at attractive returns, and how has management allocated cash?
6. What assumptions are embedded in the current price, and what fair-value range is defensible?
7. What would break the thesis, including governance and balance-sheet risks?
8. How were the relative score, evidence status, and valuation verdict calculated and versioned?

The programme is complete only when those answers are reproducible, PIT-safe, operationally fast,
and honest about what is unavailable. Until then, the current product remains a research scorecard,
not a full long-term investment analysis.
