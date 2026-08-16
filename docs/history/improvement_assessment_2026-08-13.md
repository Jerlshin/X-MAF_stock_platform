# Improvement Assessment — 2026-08-12 → 2026-08-13

**Compared:** `live-20260812T143430Z-CESC.NS-COALINDIA.NS-GAIL.NS.pdf` (47pp, before)
vs `output/pdf/phase8_release_acceptance_2026-08-13.pdf` (25pp, 6 stocks, after)
**Against:** `docs/implementation_plan_long_term_report.md` (Phases 0-8)
**Method:** code inspection, full test run, PDF diff on CESC.NS — the one stock present in both.

---

## Verdict

**Every phase in the plan landed, and several were implemented better than specified.** The report has crossed the line from *factor scorecard in analyst costume* to *an actual long-term analysis*. Professional-element coverage went from **4/17 to 15/17**.

Two things need attention before launch, one of them material. Neither is a regression — both are new-surface issues created by the new capability.

---

## 1. Same stock, both reports — CESC.NS

This is the cleanest possible measurement: identical company, 24 hours apart.

| | **Before (Aug 12)** | **After (Aug 13)** |
|---|---|---|
| Sector | `UNKNOWN` | `Energy` |
| Peer group | 10 companies, market-wide fallback | **33 companies in Energy** |
| Score / band | 28.5 — "Cautious" | **52.7 — "Upper-middle score band"** |
| Headline strength | *"Revenue acceleration: **387.6%**"* (arithmetic artifact) | *"Average annual sales growth: 8.2% vs peer median −3.7%"* |
| Peer wording | *"Stronger signal than the typical comparison company"* | *"Company 8.2% vs peer median −3.7% (group size 33). The ranking model rewards **higher** values for this factor."* |
| Business description | *"Electric Utilities within UNKNOWN. No unsourced company description has been added."* | Sourced description: integrated power utility, Kolkata licensed area, generation + distribution |
| Price | **absent entirely** | `INR 163.94`, adjusted-close basis, vs Nifty 50 |
| Financial trends | 3y CAGR only | **8-year table** (2019-2026): revenue, op margin, net income, FCF, D/E, ROE |
| ROIC | **absent** | **+9.3%, Stable (6 years)**; WACC band 9.0-13.0%; spread −3.7% to +0.3%; reinvestment 38.2%; sustainable growth 3.6% |
| Valuation | **absent** | Reverse-DCF, fair-value range, 3 scenarios, sensitivity grid, verdict "Demanding" |
| Governance | promoter −2.0pp *detected then discarded* | Promoter holding, pledge, QoQ change, bulk/block deals, insider transactions, **filed XBRL source links** |
| Thesis / falsifiers | **absent** | 3 measurable drivers + bull/base/bear + explicit falsification conditions |
| Evidence label | *"High confidence"* at 0.73 | *"Evidence: Adequate"* |
| Evidence granularity | one global number | **per-section availability ledger** (10 rows) |
| Length | 47pp for 3 stocks (**33pp of URL dump**) | 25pp for **6 stocks** |

### The score move is the proof

**28.5 → 52.7 is not drift.** It is the Phase 2 diagnosis being confirmed. The original 28.5 was produced by ranking a regulated utility against 10 arbitrary Indian companies. Against 33 actual Energy peers, CESC is mid-pack. The old number was an artifact of a broken peer group — exactly as the review predicted.

Corroborating detail: CESC's ROE previously showed *"No reliable peer comparison was available."* It now reads **12.3% vs peer median 3.7%** — a real, meaningful comparison that simply could not exist before the sector map landed.

---

## 2. Original defects — disposition

| # | Defect (Aug 12) | Status | Evidence |
|---|---|---|---|
| 1.1 | Direction-free "stronger/weaker" peer verdicts | ✅ **Fixed** | `retail_view.py:635-652` reads `term.higher_is_better`; "Stronger signal" wording deleted entirely — safer than proposed |
| 1.2 | Same fact a strength on p.2 and a warning on p.3 | ✅ **Fixed** | `health_bands.py` + callout gate at `retail_view.py:948` requires `absolute_health_status == "healthy"` **and** no `plausibility_note` |
| 1.3 | Peer group not a peer group (`UNKNOWN` → 10 market-wide) | ✅ **Fixed** | `india_sectors.py`; 500/500 classified; 417 robust / 42 thin / 3 fallback |
| 1.4 | Implausible ratios as headline strengths (387.6%) | ✅ **Fixed** | `_RULES` plausibility bands; implausible values barred from callouts |
| 1.5 | "High confidence" asserted then undercut | ✅ **Fixed** | `high` now requires evidence ≥ 0.80 (`confidence.py:315`); vocabulary → *Evidence: Strong/Adequate/Thin/Insufficient* |
| 1.6 | Section 1 asks about price, answers nothing | ✅ **Fixed** | Price facts block with adjusted-close basis + Nifty 50 comparison |
| 1.7 | Sentiment shown, does nothing, unexplained | ✅ **Fixed — better than spec.** Replaced the 0.35 cliff with a *fully continuous* function (`rules.py:170-175`), not the proposed ramp. Zero impact only at exactly neutral. |
| 1.8 | 33pp of unusable URLs, internal `indianapi://` URIs | ✅ **Fixed** | `no_internal_uri` gate passes in release acceptance |
| 1.9 | Blank page, duplicated text, BUY/AVOID labels | ✅ **Fixed** | `SYSTEM_VIEW_LABELS` → neutral score bands; `no_actionable_rank_label` gate passes |

**9 of 9 closed.**

---

## 3. Professional-standard coverage

| Element | Before | After |
|---|---|---|
| Executive summary + verdict | ⚠️ | ✅ §1 with separate valuation verdict |
| Investment thesis / catalysts | ❌ | ✅ §1 one-line + §7 measurable drivers |
| Business description | ❌ | ✅ §2 sourced |
| Industry / competitive structure | ❌ | ✅ §3 |
| Moat + trend | ❌ | ✅ §3 quantitative proxy, labelled as such |
| **ROIC vs WACC** | ❌ | ✅ §4 with band, not false precision |
| Reinvestment runway | ❌ | ✅ §4 reinvestment rate + sustainable growth |
| Capital allocation history | ⚠️ | ✅ §4 five-year capex/dividends/buybacks/debt |
| Multi-year trends | ⚠️ | ✅ §5 numeric, up to 8 years |
| **Valuation / fair value** | ❌ | ✅ §6 reverse-DCF + scenarios + sensitivity |
| Margin of safety | ❌ | ✅ evidence-scaled range |
| Risk section | ⚠️ | ✅ §7 thesis-breaking, measurable |
| Governance (India) | ⚠️ | ✅ §7 filed evidence, disclosed-not-scored |
| Scenario / sensitivity | ❌ | ✅ §6 grid + §7 bull/base/bear |
| Sources & provenance | ✅ | ✅ improved |
| Evidence disclosure | ✅ | ✅ per-section ledger |
| Reproducibility | ✅ | ✅ policy-versioned |

**4/17 → 15/17.** The two still short of full marks are ESG (partial — governance yes, E and S no) and precedent-transaction valuation (absent; reasonable to omit).

---

## 4. Implementation quality

Four decisions that improved on the plan:

1. **Analysis modules placed in `orchestration/reports/`, not `data/`/`agents/`.** Makes "display-only" structurally enforced rather than merely documented. Better than my proposal.
2. **Continuous sentiment instead of a ramp.** Removes the cliff class of bug entirely rather than moving it.
3. **`HealthAssessment` with a five-state status** (`healthy`/`caution`/`context_dependent`/`implausible`/`unavailable`) and a `headline_eligible` property. Richer than the proposed binary band, and the gate is a property rather than scattered conditionals.
4. **Fail-closed valuation guards** — financial-sector exclusion, ≥3 positive FCF observations, structural-instability check, price/market-cap validation. All four present at `valuation.py:169-215`.

Also strong: `tax_fallback_used` flag with explicit provenance string naming *section 115BAA*, and the WACC shipped as `wacc_low`/`wacc_high` with no point estimate anywhere.

### Test position

**699 passed, 11 failed, 2 skipped.** All 11 failures are environmental in this sandbox — missing `xgboost` (LambdaMART), missing `alpaca-py` (`NewsRequest` undefined), and network-dependent yfinance/FMP status strings. **None touch the report pipeline.** The report-specific suites pass clean:

```
test_report_golden, test_report_phase1_truthfulness, test_phase2_india_input_integrity,
test_phase3_scoring_policy, test_phase5_research_scorecard, test_phase6_capital_returns,
test_phase7_valuation, test_phase8_long_term_analysis, test_retail_report_view,
test_report_terminology, test_pdf_report   →  58 passed
```

Thirteen acceptance fixtures under `tests/fixtures/` carry dated, gated evidence. The release policy's claimed **709 passed / 3 skipped** is consistent with what I measured once environment gaps are accounted for.

---

## 5. Two issues to resolve before launch

### 5.1 MATERIAL — FCF-DCF is wrong for capital-intensive regulated utilities

CESC, from the current report:

- Base fair value **INR 10.72** vs price **INR 163.94** → the DCF implies the stock is worth **15× less** than it trades.
- Full range INR 5.53-25.31 — the *entire* range sits at 3-15% of market price.

**Why this happens:** CESC's FY2026 FCF is **141 INR cr against net income of 1,542 INR cr — 9.1%.** For a regulated utility in a build cycle that is structural, not distress: heavy capex against a growing regulated asset base is the business model. An FCF-perpetuity DCF on that series will always return a near-zero value.

`valuation.py:169` excludes financial-sector balance sheets. **Capital-intensive regulated utilities have the same structural mismatch and are not excluded.** The release policy notes CESC's `Energy` classification as a taxonomy limitation, but treats it as a labelling issue rather than a valuation-method issue.

The verdict *"Demanding"* is the correct output *of the method*. The method is the wrong one for the asset class.

**Recommended:** extend the `_is_financial` fail-closed guard into a general **method-eligibility gate**. When median FCF/net-income over 5 years falls below ~30%, or capex/operating-cash-flow exceeds ~70%, withhold the FCF-DCF and say so — the same fail-closed discipline already applied to negative FCF. Regulated utilities want a regulated-asset-base or earnings-power method; shipping nothing is better than shipping a 15× error. A cheap interim guard: suppress the verdict whenever fair-value midpoint is below ~25% of market price and flag it for method review.

### 5.2 MODERATE — negative P/E is displayed as a favourable comparison

MEESHO.NS, §5:

> *"Price paid for each rupee of profit **−73.79** — Company −73.79 vs peer median 126.03 (group size 38). The ranking model rewards **lower** values for this factor."*

A negative P/E means the company is **loss-making**. Presented with "lower is better" alongside a peer median of 126.03, it reads as *cheap*. This is a fresh instance of the exact defect Phase 1.1 was built to eliminate — and here the direction statement actively worsens it.

`health_bands.py:52` sets `pe_ratio` plausible range `[0.0, 500.0]`, so the value **is** correctly classified implausible and correctly barred from callouts. The gap is that implausible values are still rendered in the peer-comparison table with the direction sentence attached.

**Recommended:** when `absolute_health_status == "implausible"`, suppress the peer comparison and the direction sentence entirely; print the value with the reason only — *"Not meaningful: the company reported a loss for this period."* Same treatment for negative `price_to_fcf` and negative `pb_ratio`.

---

## 6. Minor

- **Truncation.** Health notes are being cut mid-word in the PDF table (*"The absolute health of this value is no…"*, *"Capital spending intensity is contextual;…"*). Widen the column or shorten the notes — a truncated caveat is worse than none.
- **Benchmark depth.** Nifty 50 store holds 350 daily bars from 2025-03-10, so only 1y benchmark comparison exists; 3y/5y excess returns show `null`. Correctly disclosed in the policy. Backfill is a data task, not a code one.
- **MEESHO "5y capex 197.19" with issuance 6,547.13** — a recent IPO with 2 years of history. Labelling this "5y" is inaccurate; the coverage dict tracks actual periods, so surface the real count in the header.

---

## Bottom line

| Measure | Before | After |
|---|---|---|
| Professional elements | 4 / 17 | **15 / 17** |
| Original defects open | 9 | **0** |
| Report pages (3 stocks) | 47 | ~12 |
| Peer group | 10, market fallback | 33-38, sector |
| Can it answer *"what is it worth?"* | No | **Yes** |
| Can it answer *"what would prove this wrong?"* | No | **Yes** |
| Report-pipeline test failures | — | **0** |

The five questions set as the programme's definition of done are now answerable for a covered stock, with a source for each — subject to fixing §5.1, which currently makes the *fourth* answer wrong for utilities specifically.

**Recommended before launch:** §5.1 (valuation method-eligibility gate) is a launch blocker. §5.2 and the truncation in §6 are same-sprint fixes.
