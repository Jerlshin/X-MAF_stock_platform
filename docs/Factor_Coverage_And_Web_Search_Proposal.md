# Long-Term Factor Coverage and Data Acquisition Proposal

**Date:** 2026-07-20
**Scope:** US and India long-term equity analysis
**Status:** Proposal for review — no implementation started

---

## 1. Verdict first

Three conclusions, each grounded below.

**1. The system covers value, quality, and growth well; it covers almost nothing else.** Of the factors that the literature treats as load-bearing for long-horizon returns, the US model captures profitability and valuation thoroughly and omits investment/asset growth, accruals, shareholder yield, and analyst revisions entirely. India's model is the mirror image — pure price/technical, zero fundamentals. Neither market has any ownership or flow data.

**2. Claude Code's web search tool cannot be copied, because it is not client-side code.** It is a thin caller for Anthropic's server-side `web_search_20250305` tool. The correct move is not to copy anything but to call that same server tool directly from the API — or to use a cheaper search API if the model wrapper is not needed.

**3. Web search is the wrong acquisition path for most of the gaps.** Structured factors — promoter holding, pledge percentage, 13F positions, bulk deals — need filing-level connectors, not search. Search results carry no reliable timestamp and no schema, which disqualifies them from any point-in-time feature panel. Web search belongs in the narrative layer, plus one bounded use described in §6.3 that is genuinely valuable.

**4. India's supporting layer is broken in ways that outrank any new factor.** No fundamental model, US regime labels applied to Indian stocks, sector metadata 57.8% unknown, and no sentiment signals reaching it. §8 Phase 0 addresses this before factor work begins, because factors added to that foundation cannot be evaluated honestly.

**5. Ownership data needs an ingestion layer of its own, and the schema decision is the whole game.** Separating `as_of_date` from `filing_date` is what makes ownership usable as a point-in-time feature rather than a source of look-ahead. §7 specifies the design.

---

## 2. Method

**Codebase inspection (primary evidence).** Direct reads of `config/fundamental.py`, both `feature_columns.json` artifacts, `score_engine.py`, the regime module, and the X-MAF connector layer. Gap claims come from a keyword probe across the feature-producing modules, not from recollection.

**Literature grounding.** Factor selection is grounded in published evidence rather than intuition, with sources in §8. Where a finding is single-source or has a surprising sign, this document says so rather than smoothing it over.

---

## 3. Factors required for long-term analysis

Ordered by weight of evidence. "Long-term" here means 6–12 month forward excess return, matching the existing label definitions.

### 3.1 Core cross-sectional factors (both markets)

| Factor | Rationale | Typical proxies |
|---|---|---|
| **Value** | Foundational in the Fama-French three- and five-factor models | B/P, E/P, FCF/P, EV/EBITDA |
| **Profitability (RMW)** | Added in FF5 after the three-factor model was shown inadequate | ROE, ROIC, gross profitability, operating margin |
| **Investment (CMA)** | Added in FF5 alongside profitability; conservative investors outperform aggressive | Total asset growth, capex intensity, equity issuance |
| **Size** | Long-standing, though weakest of the set | Market cap |
| **Momentum** | Explicitly acknowledged but omitted from FF5 for construction reasons | 6m and 12m price return, skipping the most recent month |
| **Low volatility / beta** | Long-horizon defensive premium | Trailing volatility, market beta, downside beta |

The five-factor model explains roughly 71–94% of cross-sectional variance in returns for size, value, profitability and investment portfolios — which is the reason investment and profitability belong in any serious long-horizon model, not just value.

### 3.2 Earnings quality and distress

| Factor | Rationale |
|---|---|
| **Accruals** | High positive accruals predict underperformance; earnings backed by cash rather than accounting adjustments is the signal |
| **Piotroski F-score** | Nine-point profitability/leverage/efficiency checklist; adds meaningful annual return on high book-to-market names and remains robust after controlling for momentum, accruals, and new issuance |
| **Altman Z / distress** | Bankruptcy and delisting risk, especially important given the survivorship discussion in the India dataset plan |
| **Shareholder yield** | Dividends plus net buybacks; share-count change is itself a signal |

### 3.3 Expectations and information flow

| Factor | Rationale |
|---|---|
| **Analyst estimate revisions** | Revisions predict relative returns; forecast *levels* are already priced in, revisions are not. Some evidence suggests price momentum loses predictive power once information momentum is controlled for |
| **Forecast dispersion** | Earnings-momentum strategies perform better on low-dispersion names |
| **Narrative / sentiment** | Already implemented — see §4.4 |

### 3.4 Ownership and flow

| Factor | US | India |
|---|---|---|
| **Insider transactions** | Form 4, near-real-time, actual buy/sell attribution | Promoter dealings, disclosed |
| **Institutional holdings** | 13F, quarterly, ~45-day lag | FII/DII holdings, quarterly |
| **Promoter holding + change** | n/a | Central to Indian equity analysis |
| **Promoter pledge %** | n/a | Distress signal; pledging or reducing holding signals negative promoter sentiment |
| **Bulk / block deals** | Less central | Daily, with genuine buy/sell flag, quantity, price, counterparty |
| **Delivery percentage** | Not published | Daily; separates ownership transfer from intraday churn |

One caution worth carrying forward. The clearest academic study found on promoter shareholding reports that *positive* changes in promoter shareholding were **negatively** related to returns among NIFTY Small Cap 250 high book-to-market names. That sign is counterintuitive and comes from a single study on a narrow universe. Treat promoter-holding direction as an open empirical question to be validated on your own walk-forward, not as a known-sign feature.

### 3.5 India-specific structural factors

Governance and group affiliation, related-party transaction intensity, auditor changes, and free-float adjusted size. These are harder to source and should be considered a later phase.

---

## 4. What is already covered

Verified by direct inspection.

### 4.1 Deterministic peer-relative score

Four dimensions, thirteen metrics, sector-relative percentiles with a five-peer floor:

```
quality    w=0.35   roe, operating_margin, fcf_conversion, ocf_to_ebitda
growth     w=0.25   revenue_cagr_3y, fcf_cagr_3y, revenue_acceleration
safety     w=0.25   debt_to_equity, current_ratio, net_debt_to_ebitda
valuation  w=0.15   price_to_fcf, pe_ratio, pb_ratio
```

### 4.2 US LambdaMART — 73 features

23 base factors, 42 sector-relative derivatives, 8 regime columns. Base factors:

```
market_cap, roe, roa, roic, operating_margin, fcf_conversion, ocf_ebitda,
revenue_cagr, revenue_accel, eps_growth, fcf_growth, debt_to_equity,
current_ratio, pe_ratio, pb_ratio, ev_ebitda, price_to_fcf, peg_ratio,
alpha_quality_growth, alpha_efficient_growth, alpha_value_quality,
alpha_fcf_momentum, alpha_roic_spread
```

### 4.3 India LambdaMART — 54 features

Entirely price and volume derived. **Zero column overlap with the US contract.** Momentum (1/3/6/9/12m), volatility (1/3/6/12m), drawdown (6/12m), moving-average positioning, 52-week gaps, `avg_volume_3m`, `avg_delivery_qty_3m`, `avg_delivery_pct_3m`, `volume_trend_1m_12m`, plus sector-relative versions.

### 4.4 Regime and sentiment

Regime: four rule-based classifiers over SPY, ^VIX, and FRED series — hardcoded to US inputs. Sentiment: three modalities (news, social, transcript) through the X-MAF cascade, fed by four US-centric feeders.

### 4.5 Regime classifier — current behaviour and known limits

Recorded here because these thresholds and design choices currently exist only in code.

**Thresholds as implemented:**

| Classifier | Rule |
|---|---|
| Equity trend | `BULL` if 6m return > +8% **and** drawdown shallower than −10%; `BEAR` if 6m return < −8% **or** drawdown deeper than −20%; else `SIDEWAYS` |
| Volatility | VIX vs 33rd/67th percentile of trailing 252 days, after discarding values above mean + 3σ; falls back to hardcoded 15/25 below 63 observations |
| Rates | 6m change in fed funds: > +0.50pp `TIGHTENING`, < −0.50pp `EASING`, else `NEUTRAL` |
| Macro growth | 10y−2y slope < −0.10 short-circuits to `CONTRACTION`; positive slope with rates falling >0.25 `RECOVERY`, rising >0.25 `SLOWDOWN`, else `EXPANSION` |
| Overall | `RISK_ON` if BULL and not HIGH_VOL; `RISK_OFF` if BEAR or HIGH_VOL; else `MIXED` |

**Five limits that should be fixed or explicitly accepted:**

1. **`overall_regime` ignores rates and macro entirely.** Only equity trend and volatility feed it. An inverted curve with `CONTRACTION` macro still reports `RISK_ON` when the index is up and volatility is calm. Rates and macro reach the final score only through the combiner's separate modifiers.
2. **Hardcoded to US inputs.** `benchmark_symbol="SPY"`, `vix_symbol="^VIX"`, and FRED series for rates. No market parameter reaches `load_regime_market_data`, so India runs classify Indian stocks against the US regime. `config/fundamental.py` already declares `MARKET_BENCHMARKS = {"US": "^GSPC", "INDIA": "^NSEI"}` and nothing reads it.
3. **`confidence` is a data-completeness score, not statistical confidence.** It is the fraction of the four sub-regimes that are not `UNKNOWN`. A value of 1.0 means all four inputs were present, not that the call is strong. The name invites misreading in reports.
4. **Mixed threshold philosophy.** Volatility self-calibrates to the trailing year; equity thresholds are fixed constants. In a low-return decade `BULL` would rarely fire while the volatility classifier keeps working normally. None of these constants appear to be backtested.
5. **Two features computed but inert.** `adx_14` only appends a driver string inside the `SIDEWAYS` branch and never changes a label; it also returns `None` unless the price frame carries ≥150 rows with high/low/close. `sector_breadth` is declared in the schema and never computed at all.

---

## 5. Coverage matrix

`FULL` = in the production model. `PARTIAL` = a proxy exists but not the canonical measure. `NONE` = verified absent.

| Factor | US | India | Notes |
|---|---|---|---|
| Value | **FULL** | NONE | pe, pb, ev_ebitda, price_to_fcf, peg |
| Profitability | **FULL** | NONE | roe, roa, roic, margins |
| Growth | **FULL** | NONE | revenue/fcf CAGR, eps growth, acceleration |
| Leverage / safety | **FULL** | NONE | debt_to_equity, current_ratio, net_debt_to_ebitda |
| Size | **FULL** | NONE | market_cap |
| Momentum | NONE | **FULL** | India has 1–12m; US has no price features |
| Low volatility | NONE | **FULL** | India has 1–12m volatility and drawdown |
| Volume / liquidity | NONE | **FULL** | India also has delivery %, the best available proxy |
| **Investment (CMA)** | **NONE** | NONE | `asset_growth`, `capex_intensity` absent |
| **Accruals** | **NONE** | NONE | `fcf_conversion` and `ocf_ebitda` are partial proxies only |
| **Piotroski F-score** | **NONE** | NONE | Components partly present, score not computed |
| **Distress / Altman Z** | **NONE** | NONE | Absent |
| **Shareholder yield** | **NONE** | NONE | `dividend`, `buyback`, `shares_outstanding` absent |
| **Beta** | **NONE** | NONE | Absent both markets |
| **Analyst revisions** | **NONE** | NONE | `analyst`, `estimate`, `revision` absent |
| **Insider transactions** | **NONE** | NONE | Absent |
| **Institutional / FII / DII** | **NONE** | NONE | Absent |
| **Promoter holding + pledge** | n/a | **NONE** | Absent |
| **Bulk / block deals** | NONE | **NONE** | Absent |
| Narrative sentiment | **FULL** | NONE | Engine works; India feeders return nothing |
| Regime context | **FULL** | **NONE** | India runs receive US regime labels |

**The single largest structural gap is not any one factor — it is that the two markets share no features at all.** US is fundamentals-only, India is technicals-only. Neither is a complete long-horizon model on its own.

---

## 6. Web search: findings and recommendation

### 6.1 The Claude Code question, answered

Claude Code's `WebSearch` is **not copyable client code**. It calls Anthropic's server-side `web_search_20250305` tool; the search executes on Anthropic infrastructure and returns results into the model's context. Community repositories containing decompiled Claude Code source exist, but they contain the *caller*, not the search engine — copying them yields nothing runnable.

What you can do instead is call the same server tool directly:

```python
tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]
```

### 6.2 Options compared

| Option | Price / 1k | Notes |
|---|---|---|
| **Anthropic web search** | $10 + tokens | Model decides when to search; citations with `url`, `title`, `page_age`, `cited_text`; `allowed_domains` / `blocked_domains`; `max_uses` cap |
| **Brave Search API** | $5 | Independent index, does not log API query data — relevant for financial applications |
| **Perplexity Search API** | $5 | Comparable price point |
| **Exa** | $7 | Neural/embedding search, ranks by meaning; 20k free requests monthly |
| **Tavily** | ~$8 | Agent-optimised, search plus extraction in one call |

One competitor blog claims Anthropic's search runs on Brave's index, making it "a wrapper around Brave at double the price." That is a single interested source and is not corroborated here — noted, not relied upon.

### 6.3 Recommendation

**Use web search for two bounded purposes, and not for structured factor data.**

**Purpose A — India news feeder.** Subclass `BaseFeeder`, implement `_fetch(IngestionRequest) -> List[IngestedSignal]`. This inherits dedup, salience ordering, credibility weighting, and the whole Tier0→FinBERT→Tier2→fusion cascade at no additional cost, and it fills the confirmed hole where India tickers currently receive zero signals.

**Purpose B — domain-bounded filing retrieval.** This is where `allowed_domains` earns the price premium. Restricting search to `nseindia.com`, `bseindia.com`, and `sec.gov` converts a general web search into a bounded filings locator — useful for finding the right document, which a dedicated connector then parses. The parsing must not come from the search snippet.

**Why not a general query tool:** the codebase currently has no tool-calling infrastructure of any kind, and its scoring path is fully deterministic and reproducible. Introducing LLM-driven retrieval inside that path trades away reproducibility. If the consumer is a human doing ad-hoc research, a query tool is fine and should live outside the scoring path.

**Why search cannot supply structured factors:** `IngestedSignal` requires `published_at`, and the aggregator sorts and dedups on it. Search results supply only a coarse `page_age`. A feature panel built on approximate dates cannot support point-in-time discipline, and would quietly contaminate any backtest.

### 6.4 Correct acquisition path per gap

| Gap | Source | Reliability |
|---|---|---|
| Accruals, asset growth, shareholder yield, F-score, Altman Z | **Derivable from statements already fetched** | High — no new source needed |
| US insider (Form 4), 13F | SEC EDGAR via `edgartools` (MIT-licensed) | High — official, free, structured |
| India promoter / pledge / FII / DII | NSE shareholding pattern, quarterly | Medium — endpoints are undocumented and require cookie handling |
| India bulk / block deals | NSE large-deal endpoint, daily | Medium — same caveat, but clean daily timestamps |
| Analyst revisions | Licensed vendor | Low without paid data |
| News / narrative | Web search feeder | Runtime only |

**The most valuable finding in this table:** accruals, asset growth, shareholder yield, F-score and Altman Z can all be computed from the statements the ingestion layer *already downloads*. Five of the highest-evidence missing factors need no new data source at all — only new derivation logic in `_snapshot_base_metrics`.

---

## 7. Ownership and flow ingestion design

Ownership data is the register of who holds the shares and how that is changing — distinct from what the company earns and from what the price did. It is absent for both markets today. This section specifies how to acquire it, because the acquisition design determines whether it can ever become a model feature.

### 7.1 The one schema decision that matters

**`as_of_date` and `filing_date` must be separate fields.**

An Indian shareholding pattern describes ownership *as of* quarter end but is *filed* weeks later. A 13F reports positions as of quarter end with roughly a 45-day lag. If a feature panel joins these on `as_of_date`, the model sees information that did not exist on the rebalance date, and the backtest inflates. Availability must key on `filing_date`; the value keys on `as_of_date`.

The existing `FundamentalSnapshot` has a single `as_of_date` and no filing concept, which is why ownership belongs in its own schema rather than as extra fields on the current one. The cadences also differ — quarterly filings versus daily deals — and so do the sources.

### 7.2 Proposed structure

Mirrors the existing `data/fundamental/` pattern so the storage and caching behaviour is already understood.

```text
data/ownership/
├── schemas.py              OwnershipSnapshot, DealEvent, InsiderTransaction
├── store.py                OwnershipStore — SQLite, same shape as SnapshotStore
├── india/
│   ├── shareholding.py     NSE quarterly pattern: promoter, pledge, FII, DII, MF, public
│   └── deals.py            NSE bulk/block deals, daily
└── us/
    ├── insider.py          EDGAR Form 4 via edgartools
    └── institutional.py    EDGAR 13F via edgartools
```

**Core records:**

| Record | Grain | Key fields |
|---|---|---|
| `OwnershipSnapshot` | ticker × quarter | `as_of_date`, `filing_date`, `promoter_pct`, `promoter_pledged_pct`, `fii_pct`, `dii_pct`, `mf_pct`, `public_pct`, `source` |
| `DealEvent` | ticker × trade × counterparty | `trade_date`, `client_name`, `buy_sell`, `quantity`, `price`, `deal_type`, `exchange` |
| `InsiderTransaction` | ticker × filing × insider | `transaction_date`, `filing_date`, `insider_name`, `role`, `transaction_code`, `shares`, `price`, `shares_after` |

`DealEvent` is the record that answers the buy-versus-sell question directly. Bulk and block deals carry a disclosed side, not an inferred one, and they are published daily with clean timestamps — the cleanest ownership-adjacent data available in India.

### 7.3 Source reliability, stated plainly

| Source | Access | Reliability |
|---|---|---|
| EDGAR Form 4 / 13F | `edgartools`, MIT-licensed, no key | **High** — official, free, structured, stable |
| NSE bulk/block deals | `snapshot-capital-market-largedeal` endpoint | **Medium** — undocumented, needs cookie handling, can change without notice |
| NSE shareholding pattern | Community libraries (`NseIndiaApi`, `NsePython`) | **Medium** — same caveat, quarterly cadence limits blast radius |
| Screener.in | Scrape or premium CSV export | **Low for history** — current-listing only; see §9 survivorship |

The US path is materially more solid than the India path. Build US ownership first if the goal is to prove the signal exists, and India first if the goal is to serve Indian users. These are different objectives and the document does not assume which one you want.

### 7.4 Derived signals

Once ingested, the features worth computing:

- `promoter_holding_change_qoq`, `promoter_pledge_pct`, `promoter_pledge_change_qoq`
- `fii_holding_change_qoq`, `dii_holding_change_qoq`
- `net_bulk_deal_flow_30d` — signed quantity over trailing 30 days
- `insider_net_buy_90d` — US, signed from Form 4 transaction codes
- `institutional_ownership_change_qoq` — US, from 13F

---

## 8. Proposed sequence

Work is separated into the two lanes established earlier: runtime overlay needs no retraining, model features need PIT backfill and walk-forward revalidation.

### Phase 0 — India infrastructure

India currently has no fundamental model, US regime labels applied to Indian stocks, sector metadata 57.8% unknown, and zero sentiment signals. Adding factors to that foundation is building on sand, so this precedes everything else.

- **Market-aware regime inputs.** Thread `market` through `load_regime_market_data`; use `^NSEI` and an India volatility measure instead of SPY/^VIX, and Indian policy rates instead of FRED. `MARKET_BENCHMARKS` is already declared and unread.
- **Sector metadata backfill.** Lift coverage above the `MIN_SECTOR_PEER_COUNT = 5` floor so peer-relative scoring stops falling back to market-wide groups for most Indian names. This silently degrades the deterministic score today.
- **India sentiment feeder.** Promoted here from its own phase, since it is part of the same "India's supporting layer is missing" problem.

*Mixed lanes — the regime and feeder work is runtime; sector backfill touches the training panel.*

### Phase 1 — Derived factors from existing data (no new source)

Add to `_snapshot_base_metrics` and the deterministic config: `total_asset_growth`, `capex_intensity`, `accruals`, `shares_outstanding_change`, `dividend_yield`, `buyback_yield`, `piotroski_f_score`, `altman_z`.

*Model-feature lane.* Requires PIT backfill across the historical panel, retraining, and a walk-forward comparison proving IC/NDCG improves. The parity harness must pass afterwards. Highest value per unit of effort because the acquisition problem is already solved.

**Note:** this is US-only in effect. India's contract carries no fundamentals for these to attach to until Phase 4.

### Phase 2 — Ownership ingestion layer

Build §7 — schemas, store, and fetchers — and begin accumulating data. Ingestion is deliberately separated from consumption: the layer can run and collect for weeks before anything depends on it, which also reveals how often the NSE endpoints break before that fragility is load-bearing.

*Neither lane — this is plumbing.* Start with EDGAR (high reliability) to prove the pattern, then NSE.

### Phase 3 — Ownership as runtime risk overlay

Promoter pledge, promoter holding change, and recent bulk/block deals surfaced as combiner risk modifiers and report content. *Runtime lane — no retraining.* Validates the signal before committing to a PIT backfill.

### Phase 4 — Cross-market feature parity

Add momentum, volatility and liquidity to the US contract; add fundamentals to India's. This is the structural fix and the largest piece of work. Both are full retrains.

### Phase 5 — Ownership as model features

Only if Phase 3 shows the signal is real. Requires PIT ownership history with correct `filing_date` alignment per §7.1, and inherits the survivorship problem in §9.

### Phase 6 — Cross-market common core

Target shared factor families, not identical columns. Preserve market-specific
extensions such as India delivery/promoter data and US insider/13F data.
Promote ownership into models only after adequate PIT history and walk-forward
evidence.

The implementation treats size, quality, growth, investment, balance-sheet
safety, valuation, earnings quality/distress, shareholder yield, momentum,
volatility/drawdown, trend, liquidity, and peer-relative factors as the shared
semantic core. India delivery liquidity and US market-regime inputs remain
market extensions. Ownership is excluded by default; a candidate experiment
adds shared institutional ownership plus the applicable market disclosure
families. A promotion decision must demonstrate sufficient filing-gated
history and coverage, comparable walk-forward folds, non-regressing rank IC
and NDCG@10, and stable positive rank IC before final training or live artifact
loading is allowed.

---

## 9. Risks and open questions

**Promoter-holding sign is unresolved.** The one study located reports a negative relationship between promoter-holding increases and returns on a narrow small-cap value universe. Do not assume direction; validate on your own walk-forward.

**NSE endpoints are undocumented.** The bulk-deal and shareholding endpoints used by community libraries are not a published API. They require cookie handling and can change without notice. Budget for breakage.

**Survivorship contaminates any Screener-sourced ownership panel.** Already documented in the India plan: the price universe is survivorship-safe, but metadata joined onto it is not — sector coverage is 57.8% unknown for exactly this reason. Ownership data would fail the same way, and worse, because the missing names are the informative ones.

**Adding factors does not guarantee improvement.** Every addition must clear out-of-sample IC/NDCG on the existing walk-forward machinery. The `label_experiments/` structure already supports this. A factor that does not clear it is surface area, not alpha.

---

## 10. Sources

- [A five-factor asset pricing model — Fama & French, ScienceDirect](https://www.sciencedirect.com/science/article/abs/pii/S0304405X14002323)
- [How well has the Fama-French five-factor model explained asset returns: a systematic literature review](https://hrmars.com/papers_submitted/21632/how-well-has-fama-french-five-factor-model-explained-asset-returns-a-systematic-literature-review.pdf)
- [Fama and French: The Five-Factor Model Revisited — CFA Institute](https://blogs.cfainstitute.org/investor/2022/01/10/fama-and-french-the-five-factor-model-revisited/)
- [Fama-French 5-factor model: five major concerns — Robeco](https://www.robeco.com/en-int/insights/2024/10/fama-french-5-factor-model-five-major-concerns)
- [Piotroski F-Score — Wikipedia](https://en.wikipedia.org/wiki/Piotroski_F-score)
- [Researching the Quality Factor with Alphalens and Zipline — QuantRocket](https://www.quantrocket.com/blog/piotroski-f-score/)
- [This academic can help you make better investment decisions – Piotroski F-Score](https://www.quant-investing.com/blog/this-academic-can-help-you-make-better-investment-decisions-piotroski-f-score)
- [Impact of Change in Promoters' Shareholding Pattern on Small-Cap-Value Equity Stocks in the NSE — MDPI JRFM](https://www.mdpi.com/1911-8074/16/1/32)
- [An Empirical Study on Promoters Shares Pledging](https://bbrc.in/wp-content/uploads/2021/05/BBRC_Vol_14_No_05_Special-Issue_02.pdf)
- [Do Analyst Estimate Revisions (Still) Help Forecast Relative Stock Returns? — Mill Street Research](https://www.millstreetresearch.com/do-analyst-estimate-revisions-still-help-forecast-relative-stock-returns/)
- [Price Momentum or Information Momentum? — PGIM Quantitative Solutions](https://cdn.pficdn.com/cms/pgimquantsolutions/sites/default/files/static_files/pdf/QMA_Price_Momentum_or_Information_Momentum.pdf)
- [Dispersion in Analyst Forecasts and the Profitability of Earnings Momentum Strategies — SSRN](https://papers.ssrn.com/sol3/Delivery.cfm/SSRN_ID270036_code010523600.pdf?abstractid=270036&mirid=1)
- [Web search tool — Claude Platform Docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool)
- [anthropics/claude-code — GitHub](https://github.com/anthropics/claude-code)
- [Reverse Engineering Claude Code Web Tools — Medium](https://medium.com/@liranyoffe/reverse-engineering-claude-code-web-tools-1409249316c3)
- [Best Web Search APIs for AI Applications in 2026 — Firecrawl](https://www.firecrawl.dev/blog/best-web-search-apis)
- [The best web search APIs for AI in 2026 — Brave](https://brave.com/learn/best-search-api-2026/)
- [Bulk Deals / Block Deals / Short Selling Archives — NSE India](https://www.nseindia.com/report-detail/display-bulk-and-block-deals)
- [NseIndiaApi documentation](https://bennythadikaran.github.io/NseIndiaApi/api.html)
- [NSE Large Deal API — Unofficed](https://unofficed.com/nse-python/nse-large-deal-api/)
- [dgunning/edgartools — GitHub](https://github.com/dgunning/edgartools)
