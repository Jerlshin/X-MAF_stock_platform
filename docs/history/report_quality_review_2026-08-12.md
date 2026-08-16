# Long-Term Report Review — Codebase vs Professional Analyst Standard

Reviewed artifact: `live-20260812T143430Z-CESC.NS-COALINDIA.NS-GAIL.NS.pdf` (47 pages, analyst audience)
Reviewed code: `src/investment_research/` @ 2026-08-12
Scope: long-term horizon only.

---

## 0. Verdict in one paragraph

The **plumbing is good** — deterministic adapter, score reconciliation that actually adds up, confidence decomposition, evidence provenance, a real "unavailable ≠ score of 0" policy. That is more discipline than most retail products have. But the **report is not yet a long-term investment analysis**. It is a *peer-percentile factor scorecard* wearing the vocabulary of an analyst report. The confusion you're feeling is not a wording problem; it comes from five concrete defects, three of which are one-file fixes. The bigger gap is that the four things a professional long-term analyst actually concludes with — *what the business is, what it earns on capital, what it's worth, and what would break the thesis* — are all absent.

---

## Part 1 — What is actually broken in the current report

Ordered by how much confusion each causes.

### 1.1 CRITICAL: Peer comparisons print a direction-free "stronger/weaker" verdict

This is the single largest source of "the report feels confusing."

Page 2, GAIL:
> **Growth in the company's asset base: 3.0%** — *Stronger signal than the typical comparison company (13.0%; group size 10).*

Any reader sees `3.0% vs 13.0%` and concludes GAIL is **behind**. It is actually **ahead**, because `total_asset_growth` is a *lower-is-better* factor (the asset-growth anomaly — `config/fundamental.py:38-45`). The report never says so.

Same trap fires on:

| Metric | Company | Peer median | Reader thinks | Model means |
|---|---|---|---|---|
| Total asset growth (GAIL) | 3.0% | 13.0% | worse | **better** (low growth = disciplined) |
| Accruals (COALINDIA) | −12.5% | −3.9% | worse | **better** (profit is cash-backed) |
| Capex intensity | 21.3% | — | good? | lower-is-better |

**Root cause (verified):** `TermDefinition.higher_is_better` **already exists and is already correct** for every metric (`orchestration/reports/terminology.py:28,171,181,201,211`). `_metric_views()` simply never reads it when composing `peer_text` (`orchestration/reports/retail_view.py:293-299`). Worse — `term.interpretation` and `term.caveat` *are* computed at `retail_view.py:300-302` and then **silently dropped by the PDF renderer**, which only renders `plain_name / technical_name / value / meaning / peer_text` (`layered_pdf_report.py:566-580`).

So the explanation that fixes this is already written, already reviewed, and never reaches the page.

**Fix:** rewrite `peer_text` to be self-explaining and add the interpretation column.

```
Company 3.0% vs peer median 13.0% — lower is better here, so GAIL ranks
in the stronger half. Rapid asset growth needs to be supported by
improving profit and cash flow.
```

### 1.2 CRITICAL: The same fact is a strength on one page and a warning on the next

GAIL, page 2 — listed with a green `+` marker:
> Average annual sales growth **−4.0%** — Stronger signal than the typical comparison company (−5.7%)

GAIL, page 3 — "Other caution points":
> Negative 3-year revenue CAGR

Both are true (it beats a terrible peer set while shrinking in absolute terms), but the report never reconciles them, so it reads as self-contradiction. **The missing concept is absolute vs relative.** A percentile rank says *"less bad than the others"*; it never says *"good."*

**Fix:** every peer-relative claim needs an absolute qualifier attached at the same point of use — `"−4.0% (sales are shrinking), but still ahead of the peer median of −5.7%"`. Add an explicit `absolute_flag` to `MetricView` sourced from a per-metric "healthy band" table, so the `+` marker cannot appear on an absolutely-negative value without the caveat.

### 1.3 CRITICAL: The peer group is not a peer group

Every stock reads:
> *Compared with 10 companies in the wider INDIA because a strong same-sector group was unavailable.*

**Root cause (verified):** `data/adapters/india_fundamental.py:103` —
```python
sector = str(profile.get("mgSector") or profile.get("sector") or "UNKNOWN")
industry = str(profile.get("mgIndustry") or profile.get("industry") or "UNKNOWN")
```
IndianAPI populates `mgIndustry` (`"Coal"`, `"Natural Gas Utilities"`, `"Electric Utilities"`) but **not** `mgSector`. Sector collapses to `UNKNOWN` → `_peer_groups()` can't hit `MIN_SECTOR_PEER_COUNT = 5` (`agents/fundamental/score_engine.py:34-50`) → everything falls back to a market-wide bucket of 10.

Consequences cascade through the whole report:
- Coal India is valuation-ranked against unrelated companies. A P/B or dividend-yield percentile across mixed sectors is **noise**.
- `peer_universe` confidence component is pinned at 0.5 for every stock (`combiner/confidence.py:113-120`), permanently capping confidence.
- The word `UNKNOWN` is printed to the user 6+ times, including in the summary table.

This is a data-mapping bug with an outsized blast radius. **Highest ROI fix in the entire list.**

**Fix:** (a) fall back to `mgIndustry` when `mgSector` is missing; (b) ship a static `industry → GICS sector` map for the NSE universe; (c) never print `UNKNOWN` — say *"Sector not classified"*; (d) if the peer group is market-wide, **suppress valuation percentiles entirely** rather than reporting a meaningless rank.

### 1.4 HIGH: Numbers that are obviously broken are printed as headline strengths

CESC's *number-one stated strength*:
> **Whether sales growth is speeding up: 387.6%** — Stronger signal than the typical comparison company (2.1%)

And GAIL: **−373.4%**. COALINDIA: **−454.7%**.

`revenue_acceleration` is a difference of growth rates; when the prior-year growth rate is near zero the ratio explodes. These are arithmetic artifacts, not business facts. Printing `387.6%` as the leading strength of a company scoring 28.5/100 destroys reader trust in everything else on the page.

**Fix:** winsorize ratio factors at the peer 1st/99th percentile before scoring *and* before display; suppress any factor whose absolute value exceeds a plausibility band from the callout/strength selector; add a unit test asserting no displayed percentage metric exceeds ±200% without an explicit "distorted by a small base" note.

### 1.5 HIGH: "High confidence" is asserted and then immediately undercut

> *"Confidence in that reading is **high**, though the comparison group is broad or small."*

Verified arithmetic for GAIL from the appendix (page 11): weighted evidence = **0.732** against components of 0.5 (peer universe), 0.43 (sentiment), 0.5 (regime coverage), 0.67 (fundamental quality). `assign_confidence_label` (`combiner/confidence.py:301-311`) returns `"high"` at `evidence ≥ 0.70, agreement ≥ 0.60`.

Two problems: the threshold is too generous for a label the user reads as *"trust this"*, and the sentence structure is self-defeating. Also note component weights sum to **1.05**, not 1.0 (the ownership bonus), so "0.73" isn't on the scale a reader assumes.

**Fix:** raise `high` to `evidence ≥ 0.80`; rename the user-facing scale to *Evidence: Strong / Adequate / Thin / Insufficient* — it measures data completeness, not correctness, and the current word invites exactly the wrong reading. Print the numeric `0.73 / 1.00` next to the word.

### 1.6 HIGH: Section 1 asks a question it never answers

Heading: **"1. What is this company and how has its price moved?"**
Body: *"The available company profile identifies the business as Natural Gas Utilities within UNKNOWN. No unsourced company description has been added."*

A price chart image *is* rendered (verified: 445×189 px on pages 2, 4, 7) but **not one number about price appears anywhere in the report** — no current price, no market cap, no 1y/3y/5y return, no Nifty-relative performance, no 52-week range, no drawdown. For a *long-term* product this is the most conspicuous omission.

Also, `"No unsourced company description has been added"` is an internal engineering policy statement leaking to the user. It tells them nothing about GAIL.

**Fix:** replace with a real 3-sentence business description sourced from the annual report / exchange filing (cited), plus a price fact block: `price, market cap, 1y/3y/5y total return vs Nifty 50, 52-week range, distance from 5y high`.

### 1.7 MEDIUM: Sentiment is displayed prominently, then does nothing, unexplained

CESC: *"The recent-news score is **+0.34**"* → `Recent-news adjustment: 0.0`.
GAIL: *"+0.48"* → `+0.3`.

**Root cause (verified):** hard cliff at 0.35 in `combiner/rules.py:164`. CESC at 0.34 falls into the neutral bucket and gets exactly zero. The reader sees a positive number produce no effect and reasonably concludes the report is inconsistent.

Second problem: sentiment quality. GAIL scores **+0.48** while its own appendix lists *"GAIL shares tumble over 5%"* and *"these 7 stocks reported declining EPS for 4 straight quarters."* CESC's news drivers are **market noise, not company news**: *"Indices saw gains due to strong buying in heavyweight stocks"*, *"Nifty 50 ended up 0.36%"*.

**Fix:** (a) replace the step function with a continuous ramp so small changes don't cause cliff effects; (b) when the adjustment is 0, say *why* in one line — *"Coverage is mildly positive but below the threshold where news moves the score"*; (c) filter index-level headlines out of company sentiment (there's an entity-relevance gate to add in `data/news/planner.py`).

### 1.8 MEDIUM: Two-thirds of the document is an unusable URL dump

Pages 12–44 (**33 of 47 pages**) are a source table where:
- text extraction is broken — titles are sheared mid-word across columns;
- many "URLs" are `indianapi://news/GAIL/008d274b46656c455b...` — **internal URIs the user cannot open**, printed under a column labelled `URL`, in a section the simple report calls *"Sources you can open"*;
- there is no grouping, no relevance ordering, no dedupe by story.

Meanwhile the front page boasts *"366 directly tracked source items"* while only **4 items per stock** actually feed the score. That inflates perceived rigor.

Also: raw peer table prints full float precision — `0.0297848346691405` (page 10).

**Fix:** cap the appendix at the ~20 sources that actually drove the score, resolve or omit non-clickable URIs, round to 4 significant figures, and change the headline to *"366 items screened, 4 scored"*.

### 1.9 LOW but visible

- **Page 6 is blank** except the disclaimer (layout bug in the COALINDIA page-break path).
- **Duplicated text**: the boundary sentence appears verbatim in the top callout *and* in section 5 on the same stock's spread.
- **Label semantics**: `RANK_LABELS` maps ≥50 → BUY (`config/fundamental.py:60-65`), surfaced as *"Positive."* But the score is a percentile within 10 arbitrary companies — 50.9 literally means **"median of an arbitrary group of ten."** Calling that *Positive* is a category error, and it's why COALINDIA at 50.9 sitting 0.9 points from Neutral feels arbitrary. It is arbitrary.
- **Stale statements vs live events**: GAIL is scored on annual data to 2026-06-30 while its own news section reports a Q1 FY27 profit of ₹4,292 cr (+97%). The score cannot see the most important recent fact about the company. CESC is 134 days stale.

---

## Part 2 — How professional analysts actually do long-term analysis

Synthesized from Morningstar's published methodology, the CFA Institute report structure, and standard buy-side practice.

### 2.1 The chain of reasoning

Professional long-horizon work is a **causal chain ending in a value judgment**:

```
Business model  →  Industry structure  →  Competitive advantage (moat)
      →  Can it earn ROIC > WACC, and for how long?
      →  How much can it reinvest at that spread?
      →  Therefore: cash flows  →  Intrinsic value
      →  Compare to price  →  Verdict + margin of safety
      →  What would prove me wrong?
```

Every professional report is that chain. **The current system stops at step 1.5 and jumps straight to a verdict.**

### 2.2 The nine sections of a standard report

Per CFA Institute report structure, in order:

1. **Executive summary** — recommendation, target/fair value, expected return, thesis in 3 lines
2. **Investment thesis** — why the market is wrong, and the catalysts that close the gap
3. **Business description** — what it sells, to whom, revenue mix by segment/geography
4. **Industry analysis** — structure, growth, competitive intensity, regulation
5. **Financial analysis** — quality, growth, returns on capital, balance sheet, *trends over 5–10 years*
6. **Valuation** — DCF as primary, multiples as cross-check
7. **Risks** — what breaks the thesis, with likelihood and impact
8. **ESG / governance** — for India specifically: promoter behaviour, pledging, related-party transactions
9. **Disclosures**

### 2.3 What long-term specialists weight most heavily

**Economic moat.** A structural feature letting a firm sustain ROIC above WACC for a long period. Rated *Wide / Narrow / None*, plus a **trend** (widening / stable / eroding). Sources: intangibles, switching costs, network effect, cost advantage, efficient scale.

**ROIC vs WACC — the value-creation spread.** The core capital-allocation test. Benchmarks in common use: ROIC >200bps above WACC = comfortable excess return; 0–200bps = marginal; below WACC = **capital destruction**. Sustained ROIC >15% across a full cycle marks a durable business. Year-to-year swings >300–400bps are a red flag.

**Reinvestment runway.** `sustainable growth ≈ ROIC × reinvestment rate`. A great business with nowhere to reinvest is a dividend stock, not a compounder. This distinction is *the* long-term question and no factor score captures it.

**Capital allocation track record.** Where did the last 5 years of cash go — capex, M&A, dividends, buybacks, debt paydown — and what did each earn?

**Valuation with an uncertainty-scaled margin of safety.** DCF for fair value; the *uncertainty band* around it sets how large a discount to price is required before acting. Higher uncertainty demands a bigger discount.

**Downside first.** Balance-sheet survivability, covenant headroom, cyclicality, regulatory/commodity exposure, and — in India — promoter pledging and related-party flows.

**Explicitly de-emphasized:** short-term news flow, index moves, quarterly noise. Morningstar's methodology is explicit that analyst effort goes to long-term business drivers *rather than short-term market noise.*

### 2.4 Is the current report doing this?

| Professional element | In report? | Note |
|---|---|---|
| Executive summary + verdict | ⚠️ Partial | Label + score, no expected return, no thesis |
| Investment thesis / catalysts | ❌ **No** | No causal argument anywhere |
| Business description | ❌ **No** | One sentence containing `UNKNOWN` |
| Industry / competitive structure | ❌ **No** | Absent |
| Moat + moat trend | ❌ **No** | Absent |
| **ROIC vs WACC spread** | ❌ **No** | ROE only, unlevered-return test missing |
| Reinvestment runway | ❌ **No** | Absent |
| Capital allocation history | ⚠️ Trace | Buyback yield + dividend yield only |
| Multi-year financial trends | ⚠️ Weak | 3y CAGR in the narrative; a trend *chart* renders on p.11 but there is no numeric multi-year table and it is buried in the appendix |
| **Valuation / fair value / target** | ❌ **No** | P/E 24.5 buried in appendix, never discussed |
| Margin of safety | ❌ **No** | Absent |
| Risk section (thesis-breaking) | ⚠️ Partial | Automated flags, not analyzed risks |
| Governance / promoter risk (India) | ⚠️ Detected, not scored | Coal India promoter −2.0pp is surfaced then explicitly discarded |
| Scenario / sensitivity | ❌ **No** | Absent |
| Sources & provenance | ✅ **Strong** | Best-in-class; over-delivered |
| Confidence / uncertainty disclosure | ✅ **Good** | Honest, well-decomposed, mislabeled |
| Reproducibility / audit trail | ✅ **Strong** | Score reconciliation is genuinely good |

**Score: roughly 4 of 17 professional elements present.** The system is a rigorous *screen*, presented in the costume of an *analysis*. That mismatch — analyst-report headings over factor-model content — is precisely why it reads as confusing. The headings promise a chain of reasoning the body never delivers.

---

## Part 3 — What to build, in order

### Tier 0 — Fix confusion. No new data. ~1 sprint.

These are the changes that make the *existing* content readable. Highest value per hour by a wide margin.

| # | Change | File |
|---|---|---|
| 1 | Use `term.higher_is_better` in `peer_text`; state direction explicitly | `reports/retail_view.py:293-299` |
| 2 | Render `interpretation` + `caveat` in the metric table (already computed, currently dropped) | `reports/layered_pdf_report.py:566-580` |
| 3 | Add absolute-health flag so `+` can't sit on a negative absolute value uncaveated | `retail_view.py` `_metric_views` + new band table |
| 4 | Winsorize/suppress implausible ratio factors (`revenue_acceleration` ±387%) | `score_engine.py`, `_callouts` |
| 5 | Sector fallback to `mgIndustry` + NSE industry→sector map; never print `UNKNOWN` | `data/adapters/india_fundamental.py:103` |
| 6 | Suppress valuation percentiles when peer group is market-wide | `score_engine.py` |
| 7 | Explain a 0.0 sentiment adjustment in one sentence; ramp instead of cliff | `combiner/rules.py:164` |
| 8 | Rename confidence → **Evidence: Strong/Adequate/Thin**; raise `high` to ≥0.80; show `0.73/1.00` | `combiner/confidence.py:301` |
| 9 | Trim appendix to scored sources; drop `indianapi://` URIs; round floats to 4 s.f. | `layered_pdf_report.py` |
| 10 | Fix blank page 6; de-duplicate boundary text | `layered_pdf_report.py` |

### Tier 1 — Fill the obvious holes. Data mostly already ingested.

11. **Price & performance block** — price, market cap, 1y/3y/5y return **vs Nifty 50**, 52-week range, drawdown from 5y high. `data/adapters/india_price_history.py` already has the data.
12. **Real business description** — 3 sentences + revenue mix, from the annual report, cited.
13. **10-year financial trend tables** — revenue, EBITDA margin, ROIC, D/E, FCF. The "Annual financial trends" header on p.11 is currently empty; fill it.
14. **Entity-relevance filter on news** — drop index/market headlines from company sentiment.
15. **Interim results overlay** — `data/fundamental/interim_overlay.py` exists; use it so a +97% Q1 isn't invisible to the score.

### Tier 2 — Become an actual long-term analysis.

16. **ROIC and the ROIC−WACC spread**, with 5-year history. This is *the* missing long-term metric. ROE is leverage-contaminated — CESC's D/E of 1.73 makes its 12.3% ROE flattering.
17. **Reinvestment rate + implied sustainable growth** (`ROIC × reinvestment rate`).
18. **Capital allocation table** — 5 years of capex / M&A / dividends / buybacks / debt paydown.
19. **Valuation section** — reverse-DCF is the right first step: *"at ₹173, the market implies GAIL grows FCF at X% for 10 years"*, then judge whether that's plausible. Far more defensible than a forward DCF the system can't justify.
20. **Fair value range + margin of safety**, band scaled by the existing evidence score. This is where the confidence work finally pays off.
21. **Rule-based moat proxy** — ROIC stability, margin trend, market-share persistence → Wide/Narrow/None + trend. Label it clearly as a proxy.
22. **India governance block** — promoter pledging, related-party transactions, promoter holding trend. Coal India's −2.0pp is already detected and thrown away; surface it properly.
23. **Thesis + scenario section** — bull/base/bear with the 2–3 variables that actually swing the outcome.

### Tier 3 — Honest framing

24. **Stop calling percentile ranks BUY/Positive.** Either (a) rename to what they are — *"Factor rank: 8th percentile of screened universe"* — or (b) add valuation so the label is earned. Option (a) is free and immediately more honest; (b) is the real product.

---

## Part 4 — The single structural recommendation

Right now one document tries to be a scorecard and an analysis at once, and succeeds at neither. Split the narrative into the professional chain and let each section state its own confidence:

```
1. Verdict            score, label, fair-value range, margin of safety, 1-line thesis
2. The business       what it does, revenue mix, price & performance vs Nifty
3. Industry position  structure, moat proxy + trend
4. Returns on capital ROIC vs WACC (5y), reinvestment runway   ← currently missing entirely
5. Financial health   the existing factor table, direction-labelled + absolute-flagged
6. Valuation          reverse-DCF implied expectations + peer multiples  ← currently missing entirely
7. What could go wrong thesis-breaking risks, governance, scenarios
8. Recent developments news, filings — clearly marked "does not drive the long-term view"
9. How we got here    score reconciliation + evidence quality (keep this, it's good)
10. Sources           trimmed to what was actually used
```

Sections 4 and 6 are the ones that convert this from a screen into an analysis. Everything in Tier 0 is what makes the other eight readable.

---

## Sources

- [Morningstar Equity Research Methodology](https://www.morningstar.com/content/dam/marketing/shared/research/methodology/705988Morningstar_Equity_Research_Methodology.pdf)
- [Elements of a Company Research Report — CFA Level 1, AnalystPrep](https://analystprep.com/cfa-level-1-exam/equity/elements-of-company-research-report/)
- [Equity Research Report: Definition, Types, and Key Components — CFI](https://corporatefinanceinstitute.com/resources/valuation/equity-research-report/)
- [Equity Research Report Format + Example — Wall Street Prep](https://www.wallstreetprep.com/knowledge/sample-equity-research-report/)
- [Return on Invested Capital — Morgan Stanley Counterpoint Global Insights](https://www.morganstanley.com/im/publication/insights/articles/article_returnoninvestedcapital.pdf)
- [WACC vs ROIC: Evaluating Capital Efficiency and Value Creation — FMP](https://site.financialmodelingprep.com/education/other/wacc-vs-roic-evaluating-capital-efficiency-and-value-creation)
- [How to Measure a Company's Competitive Advantage — Morningstar](https://www.morningstar.com/stocks/how-measure-companys-competitive-advantage)
- [Quantitative vs. Fundamental Equity Investing — State Street Global Advisors](https://www.ssga.com/library-content/pdfs/insights/Quant-Investing-Comparing-and-Contrasting-Part-1-of-3.pdf)
