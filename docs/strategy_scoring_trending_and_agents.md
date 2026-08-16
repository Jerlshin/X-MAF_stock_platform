# Strategy: Launch Blockers, the Score Ceiling, Daily Trending Stocks, and the Agent Roadmap

**Date:** 2026-08-13
**Inputs:** `docs/history/improvement_assessment_2026-08-13.md`, `docs/long_term_report_release_policy.md`, code @ 2026-08-13
**Answers:** (1) are the open issues blockers, (2) can the architecture reach 90, (3) how to build a daily trending list, (4) how chart/macro/risk agents and short-term/intraday fit in.

---

## Part 1 — Launch blockers

Two blockers, one strong recommendation. Everything else is same-sprint polish.

### 1.1 BLOCKER — valuation method eligibility

Not a bug in the DCF. The DCF is correct; it is being **applied to an asset class it does not fit**.

CESC: base fair value **INR 10.72** against a market price of **INR 163.94** — the entire published range (5.53-25.31) sits at 3-15% of market price. Cause: FY2026 FCF of 141 cr against net income of 1,542 cr — **9.1% conversion**. For a regulated utility mid-build-cycle that is the business model, not distress.

Industry practice is unambiguous here: regulated utilities are valued on **Regulated Asset Base (RAB)**, with EV/RAB typically 1.0-1.5×, precisely because capex cycles distort DCF and the returns are regulator-set rather than market-set. Standard corporate DCF is understood to be the wrong tool for regulated infrastructure.

`valuation.py:169` already fail-closes on financial-sector balance sheets. The same discipline needs to extend to any structurally capex-heavy business.

**Fix — method-eligibility gate (extends the existing pattern, ~2 days):**

```python
# in calculate_valuation, alongside _is_financial
def _fcf_dcf_eligible(snapshot, capital) -> tuple[bool, str]:
    fcf_to_ni = median(fcf[y] / net_income[y] for y in last_5_years)
    capex_to_ocf = median(abs(capex[y]) / ocf[y] for y in last_5_years)
    if fcf_to_ni < 0.30:
        return False, "Free cash flow is a small and unstable fraction of reported earnings..."
    if capex_to_ocf > 0.70:
        return False, "Sustained capital intensity means free cash flow understates earning power..."
    return True, ""
```

Plus a **sanity backstop** independent of sector: if the fair-value midpoint is below ~25% or above ~400% of market price, withhold the verdict and raise a method-review flag. A 15× disagreement with the market is far more likely to be a method error than an insight.

Shipping nothing for utilities is strictly better than shipping a 15× error. `test_phase7_valuation.py` already has the fail-closed fixtures to extend.

### 1.2 BLOCKER — negative multiples rendered as favourable

MEESHO: *"Price paid for each rupee of profit **−73.79** — Company −73.79 vs peer median 126.03. The ranking model rewards **lower** values for this factor."*

Negative P/E means loss-making. Presented against a peer median of 126.03 with "lower is better", it reads as *cheap*. This is a fresh instance of the exact class of defect Phase 1.1 existed to eliminate — and the direction sentence, which fixed the original bug, actively worsens this one.

`health_bands.py:52` **does** classify it correctly (`pe_ratio` plausible range `[0.0, 500.0]`) and **does** bar it from callouts. The gap is narrow: implausible values still render a peer comparison and a direction sentence.

**Fix (~half a day):** when `absolute_health_status == "implausible"`, suppress the peer comparison and direction sentence; print value + reason only — *"Not meaningful: the company reported a loss for this period."* Same for negative `price_to_fcf` and `pb_ratio`. Add `test_report_phase1_truthfulness.py::test_implausible_metric_renders_no_direction_claim`.

This is small but I would hold launch for it, because it re-opens a defect class you have already publicly claimed to have closed.

### 1.3 Not blockers

| Item | Why it can ship |
|---|---|
| Nifty 50 store = 350 bars → 3y/5y excess null | Correctly disclosed in the release policy; data backfill, not code |
| Health notes truncating mid-word in PDF | Cosmetic, but fix same sprint — a cut-off caveat is worse than none |
| Related-party transactions unavailable | Explicitly disclosed, correctly withheld |
| Moat = quantitative proxy | Labelled honestly throughout |
| MEESHO "5y capex" on 2 years of history | Surface the true period count from the existing coverage dict |

---

## Part 2 — Can this architecture reach 90? **No. And that is arithmetic, not tuning.**

Short answer: **the current scoring is mathematically incapable of producing 90, and its practical ceiling is about 65-72.** The good news is the fix is small and well-precedented.

### 2.1 What the score actually is

From `score_engine.py:56, 311, 347, 350`:

```
metric_score      = (midrank / total) x 10                → uniform on (0, 10]
dimension_score   = mean(metric_scores in that dimension)
alpha_score       = Σ (dimension_score x normalized_weight) x 10
```

Collapsing it:

> **`alpha_score` = 100 × (weighted mean of ~21 metric percentile ranks).**

That single line explains everything. A **mean of percentile ranks** is a strongly mean-reverting statistic. Reaching 90 requires sitting in the top decile of essentially *every one* of 21 metrics simultaneously.

### 2.2 Two dimension pairs are mechanically opposed

This is the deeper problem, and it is structural rather than statistical.

| Pair | Weight | Why they fight |
|---|---|---|
| **quality ↔ valuation** | 0.25 + 0.15 = **0.40** | High ROE/margins → the market bids the stock up → high P/E, P/B, P/FCF → *valuation percentile collapses* (all three are lower-is-better) |
| **growth ↔ investment** | 0.20 + 0.20 = **0.40** | Growing revenue and FCF requires deploying capital → high `total_asset_growth`, high `capex_intensity` → *investment percentile collapses* (both lower-is-better) |

**80% of total weight sits in mechanically opposed pairs.** A company cannot be top-decile on both sides of either pair — not because the model is badly tuned, but because those are the same economic fact measured with opposite signs.

### 2.3 The ceiling, computed

Best realistic case — elite quality, elite growth, perfect safety, and the penalty those imply on valuation and investment (each ~20th percentile):

```
100 × [0.25(1.0) + 0.20(1.0) + 0.20(1.0) + 0.15(0.2) + 0.20(0.2)] = 72.0
```

With good-but-not-perfect safety (0.80): **68.0**. A balanced top-quartile-everywhere compounder: **75.0** — but that profile barely exists, because top-quartile quality and top-quartile valuation are close to mutually exclusive.

Monte Carlo over 60,000 draws with realistic factor correlations (within-dimension ρ≈0.30, quality-valuation ρ≈−0.35):

| Scenario | max | p99 | ≥70 | ≥80 | ≥90 | expected ≥90 per 500 names |
|---|---:|---:|---:|---:|---:|---:|
| Near-independent | 89.2 | 74.5 | 3.06% | 0.18% | **0.000%** | **0.00** |
| Realistic correlation | 92.4 | 77.3 | 5.21% | 0.44% | **0.0033%** | **0.02** |
| Optimistic correlation | 94.0 | 81.6 | 8.99% | 1.56% | **0.038%** | **0.19** |

Even under optimistic assumptions you would expect **fewer than one stock in the entire Nifty 500** to reach 90 — not ten per day.

### 2.4 The evidence already in front of you

- **Observed live scores:** CESC 52.7, AARTIIND 47.0, COALINDIA 50.9, MEESHO 59.1, GAIL 59.6 — a 47-60 band across six unrelated companies in five sectors.
- **`RANK_LABELS` tops out at 65.0 = "STRONG BUY"** (`config/fundamental.py:62-67`). The original design already encodes the ceiling. Whoever set 65 as the top band had seen the distribution. My computed practical ceiling of 65-72 lands exactly there.

That agreement between three independent lines — closed-form arithmetic, simulation, and the system's own thresholds — is why I am confident this is structural.

### 2.5 The fix: re-rank the composite

This is a solved problem, and both major commercial systems solve it the same way.

**Stockopedia StockRanks:** computes Quality, Value and Momentum ranks, sums them, and then **re-ranks the output from 0 to 100** across the universe.

**IBD Composite Rating:** combines EPS rank, relative strength, industry group rank, SMR and A/D, then compares the result against every other stock in the country and assigns **1 to 99**. A 99 means the stock outperformed 99% of the market. IBD's own guidance is to focus on 90+, and market leaders typically sit at 95+.

Both do exactly one thing the current pipeline omits: **a final percentile transform of the composite.**

```python
# after alpha_score is computed for the full eligible universe
universe_rank = percentile_rank(alpha_score, across=eligible_universe)  # 0-100
```

Properties this gives you, by construction:

- Full 0-100 spread. The top decile scores 90+ **because the transform guarantees it.**
- On 462 eligible names, **46 names sit at ≥90** — the 10/day requirement is satisfiable four times over, with room for absolute gates on top.
- It is monotonic: it cannot reorder anything, so no backtest or validation is invalidated. It is a presentation transform over the same ranking.

### 2.6 The honesty condition — do not skip this

Re-ranking makes 90 *achievable*, but it changes what 90 *means*:

> **90 = "ranks above 90% of the scored universe today."**
> It does **not** mean "excellent in absolute terms."

In a weak market the top decile may all be mediocre. A pure percentile system will confidently print 95 for the best of a bad bunch. Two guards:

1. **Absolute-quality gates on top of the rank.** A name cannot be surfaced in a "top" list unless it also passes absolute floors — positive ROIC−WACC spread, positive 3y revenue CAGR, D/E within its sector band, evidence ≥ Adequate. You already have the machinery: `health_bands.py` is precisely this, applied at metric level. Lift it to name level.
2. **Publish both numbers.** Keep `alpha_score` (absolute composite, 0-100, compressed, meaningful across time) *and* `universe_rank` (relative, 0-100, full spread, meaningful within a day). They answer different questions and a serious product shows both. Never let the rank silently replace the score — that is how "the best of a bad bunch" gets sold as a 95.

**Do not attempt to reach 90 by reweighting dimensions or rescaling `alpha_score`.** Reweighting cannot escape the opposed-pair arithmetic; a linear rescale is a lie about the underlying distribution. The percentile transform is the only honest route.

---

## Part 3 — Daily trending stocks (10+ per day)

### 3.1 The cadence problem, stated plainly

The fundamental score is built from **annual and interim statements**. It changes when a company reports — roughly four times a year. A "daily trending" list driven by it would be **identical for ~90 consecutive days**, then jump.

Forcing daily variety out of a quarterly signal produces noise dressed as insight. That failure mode is worse than having no daily list.

### 3.2 Two-layer design

Separate the *slow* judgement from the *fast* trigger. This is what makes a daily list both honest and genuinely daily.

```
LAYER 1 — Eligibility (slow, quarterly)      "Is this a business worth owning?"
  fundamental universe_rank + absolute gates
  → a stable, pre-vetted watchlist of ~50-150 names
  → changes only on earnings, sector reclassification, or evidence change

LAYER 2 — Trigger (fast, daily)              "Is something happening in it today?"
  momentum + relative strength + event flow
  → ranks and surfaces the daily 10-15 from within Layer 1
```

A stock appears on the daily list only if it clears **both**. That means a daily list of genuinely good businesses that are *currently moving* — rather than either a static fundamental list or a pure momentum list of low-quality movers.

### 3.3 What drives Layer 2

Established, and computable from data you already store:

- **12-1 month momentum** — return from t−12m to t−1m, deliberately **skipping the most recent month**, because short-term reversal contaminates it. This is the standard formulation and the skip is not optional.
- **Composite relative strength vs Nifty 500** — IBD's weighting is a good reference: most recent quarter 40%, then 20/20/20 across the prior three. Blend 1/2/4/6-month RS into a single sortable number.
- **Distance from 52-week high** — IBD uses this directly in the Composite Rating.
- **Volume/accumulation** — volume relative to its own 50-day average; distinguishes real participation from drift.
- **Event flow** — earnings surprise, upgrades, order wins, block deals. You already ingest all of this via the news and ownership layers.

### 3.4 Cadence and churn — the counterintuitive part

Indian momentum indices rebalance **semi-annually** (Nifty 200 Momentum 30, March/September); systematic Nifty 500 momentum strategies typically rebalance **monthly**. Nobody serious rebalances a *portfolio* daily — turnover costs destroy the edge.

But a **daily list is not a portfolio**. The resolution: refresh the *ranking* daily, and control *membership* with hysteresis — the same mechanism `label_policy.py` already implements for long-term labels.

Simulated churn on a 46-name top decile:

| Driver | Names rotating out |
|---|---|
| Daily price drift only | **0 of 46** |
| Weekly fundamental refresh | 3 of 46 |
| Quarterly earnings reset | 6 of 46 |

So a daily list is naturally stable. **Add an explicit entry/exit band** (enter at rank ≥90, exit only below 85) so a name does not flicker across the boundary — and surface *why* each name is on the list today, and how long it has been there. "New today" vs "day 6 of 12" is genuinely useful information and costs nothing to compute.

### 3.5 Guaranteeing 10 without lowering the bar

Fixed-count lists create pressure to admit weak names on quiet days. Better:

- **Publish a variable-length list with a stated floor**, e.g. *"12 names cleared today's criteria."*
- **On thin days, say so:** *"Only 6 names cleared both layers today — market breadth is narrow."* That is a real signal, not a failure.
- **Bucket by reason** so 10 slots do not all fill with the same trade: `Momentum leaders` / `Quality at a reasonable price` / `Recent positive surprise` / `Turnaround in progress`. Each bucket ranks independently, which guarantees variety and prevents a single crowded factor from monopolising the list.
- **Never pad.** A padded list trains users to ignore the list.

---

## Part 4 — Agent roadmap: chart, macro, risk, and the horizons

`agents/chart_analysis/`, `agents/macro/`, `agents/portfolio/` and `agents/risk/` are all currently **empty stubs** (2-line `__init__.py`). The graph is `fundamental → ingestion → regime → sentiment → combiner → report` (`graph.py:40-52`).

Horizon plumbing already exists — `rules.py:29-38` normalizes `short_term`, `swing`, `intraday` — but no agent produces a short-horizon signal, so short-term today is just the long-term score with different modifier weights. **That is the gap to close, and it is the same gap the trending list needs.**

### 4.1 Sequencing (each stage independently shippable)

**Stage A — Chart/technical agent** *(unlocks both short-term and the daily list)*

The highest-leverage next agent, because Layer 2 of the trending list and the entire short-term horizon depend on the same primitives.

- Outputs: 12-1 momentum, composite RS vs Nifty 500, trend state (SMA stack), ADX, ATR-normalized volatility, distance from 52w high, volume ratio, support/resistance.
- **Reuse:** `orchestration/regime/feature_builder.py:82-138` already implements ADX/ATR/true-range at index level. Lift to per-stock — do not rewrite. Note `xmaf/computational_engines/indicators.py` is an empty stub; ignore it.
- **Data check:** per-stock daily bars are in `PriceRepository`, but the **Nifty 50 benchmark store holds only 350 bars from 2025-03-10**. Backfill to 5+ years *before* building RS, or relative strength will be unusable for exactly the reason 3y/5y excess returns are currently null.
- Contract: `ChartAnalysisOutput` with the same provenance/availability discipline as `CapitalReturnsAnalysis`.

**Stage B — Trending-stocks service** *(Part 3, once A lands)*

Layer 1 = existing fundamental rank + absolute gates. Layer 2 = Stage A outputs + event flow. Delivered as a daily artifact (a live artifact page is a natural fit) rather than a PDF.

**Stage C — Risk agent** *(gates everything downstream)*

Position-level risk: ATR-based sizing, max drawdown, beta, liquidity (ADV — critical in India where small caps are untradeable at size), concentration, circuit-filter proximity. **Deliberately before portfolio:** without it, portfolio construction will happily recommend illiquid names. Risk should be able to *veto* a trending-list entry.

**Stage D — Macro agent** *(deepens the existing regime node)*

`regime/` already resolves equity trend, volatility, rates, macro — but the last two often read `UNKNOWN` (regime coverage was 0.50 in the original run). India specifics: RBI policy stance, CPI/WPI, INR, crude (energy-heavy index), FII/DII flows, monsoon. `rbi_dbie.py` exists as the entry point. Sector rotation is the payoff: which sectors the regime favours.

**Stage E — Portfolio agent** *(last, correctly)*

Needs all of the above. Suitability, sizing, diversification, horizon blending.

### 4.2 The architectural rule to hold

As agents multiply, the discipline that made Phases 1-8 succeed must not be diluted:

1. **Each horizon gets its own score contract.** `long_term_score`, `short_term_score`, `intraday_score` — separate fields, separate versions, separate validation. Do **not** overload `combined_score`. Replay history and label hysteresis depend on its meaning being stable, and a short-term signal leaking into the long-term score would silently corrupt the long-horizon backtests.
2. **New agents are display-only until separately validated.** The `--enable-capital-returns` / `--enable-valuation` / `--enable-phase8-analysis` flag pattern worked. Use it every time.
3. **Every agent output carries its own availability/evidence state**, per the ten-section ledger. Thin chart data must not make a well-sourced fundamental section look unavailable.
4. **Absolute gates travel with relative ranks everywhere.** The lesson of §2.6 generalizes: any percentile the system publishes needs an absolute floor beside it.

---

## Part 5 — Recommended order

| # | Work | Effort | Why here |
|---|---|---|---|
| 1 | Valuation method-eligibility gate (§1.1) | ~2d | Launch blocker |
| 2 | Suppress direction claims on implausible metrics (§1.2) | ~0.5d | Launch blocker; re-opened a closed defect class |
| 3 | PDF truncation + true period counts (§1.3) | ~1d | Same sprint |
| 4 | **`universe_rank` percentile transform + absolute gates** (§2.5-2.6) | ~1w | Unblocks any "top stocks" product; monotonic, so nothing revalidates |
| 5 | Benchmark backfill to 5y | ~3d | Prerequisite for RS and for 3y/5y excess returns |
| 6 | Chart/technical agent (Stage A) | ~2w | Unlocks short-term **and** the daily list |
| 7 | Trending-stocks service (Stage B) | ~1.5w | The daily-10 product |
| 8 | Risk agent (Stage C) | ~2w | Must gate the trending list before scale |
| 9 | Macro deepening (Stage D) | ~2w | Sector rotation |
| 10 | Portfolio agent (Stage E) | ~2w | Needs all the above |

**Items 1-2 before launch. Item 4 before anything is marketed as "top stocks" — without it the highest score the system can print is about 65, and a "90+ list" would be empty every single day.**

---

## Sources

- [Stockopedia — StockRanks methodology](https://www.stockopedia.com/stockranks/) · [Introduction to the StockRanks](https://learn.stockopedia.com/en/articles/3513020-introduction-to-the-stockranks)
- [IBD Stock Ratings Explained: Composite, RS, and EPS](https://ibdstock.com/ibd-stock-ratings-explained/) · [William O'Neil + Co — Proprietary Ratings](https://www.williamoneil.com/proprietary-ratings-and-rankings/)
- [Infrastructure Asset Valuation: Adapting DCF for Regulated Utilities](https://www.financial-modeling.com/infrastructure-asset-valuation-dcf-regulated-utilities-ppp-projects/)
- [Valuation drivers in utilities — IR Impact](https://www.ir-impact.com/2025/10/valuation-drivers-in-utilities-insights-from-the-sector-for-gcc-listed-companies/)
- [Does Momentum Investing Work in Indian Equities? (SSRN)](https://papers.ssrn.com/sol3/Delivery.cfm/SSRN_ID3614509_code3841858.pdf?abstractid=3614509&mirid=1)
- [The Momentum Factor — RupeeCase](https://www.rupeecase.com/learn/path-3/module-3-1-momentum-factor-deep-dive)
- [Nifty 200 Momentum 30 — 18-year backtest](https://backtestindia.com/blog/momentum-investing-india-backtest)
- [Quant Investing — value composite ranking methodology](https://www.quant-investing.com/blog/this-combined-valuation-ranking-gives-you-higher-returns-value-composite-one)
