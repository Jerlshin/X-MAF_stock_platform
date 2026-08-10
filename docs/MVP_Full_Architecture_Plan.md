# MVP Full Architecture Plan — Long-Term + Short-Term (Swing) Analysis

**Date:** 2026-08-08
**Scope:** Complete product architecture for the MVP: both horizons, new agents (chart analysis, macro, risk), orchestrator/combiner rework, unified data ingestion layer with DB cache, and a swing backtesting harness.
**Status:** Proposal for review — no implementation started.

---

## 1. Verdict first

1. **The current graph is a long-term pipeline with short-term labels bolted on.** `combiner/rules.py` already has `long_term`/`short_term`/`intraday` horizon policies, but the short-term path has no price-action input — no chart agent exists (`agents/chart_analysis/` and `xmaf/computational_engines/indicators.py` are empty). Short-term recommendations today are fundamentals re-weighted by regime, which is not a short-term product.

2. **Do not build a new pipeline for short-term — make the existing graph horizon-aware.** The state contract (`StockOrchestratorState`), node pattern, combiner rules, label policy/hysteresis, replay manifests, and report layers are all horizon-agnostic infrastructure. The MVP needs conditional routing (skip/de-weight expensive long-term nodes on short horizon, add chart/macro nodes), not a second source tree. This matches the README's own rule: "Future investment types should add their own agents/nodes and horizon policy; they should not create another source tree."

3. **The chart agent should be deterministic-first, LLM-second — same split the fundamental agent already uses.** Compute indicators, trend, and support/resistance numerically (pandas-based engine in `xmaf/computational_engines/indicators.py`); use the LLM only to interpret and narrate, never to compute. This mirrors the literature consensus: TradingAgents' technical analyst and QuantAgent's Indicator/Pattern/Trend/Risk split both feed structured indicator summaries to the LLM rather than raw charts ([TradingAgents](https://arxiv.org/abs/2412.20138), [QuantAgent](https://arxiv.org/html/2509.09995v3)).

4. **The data layer's biggest gap is a unified OHLCV store, not more providers.** Fundamentals, news (SQLite: `news_live.sqlite`), ownership, and regime market data each already have their own store/cache. Price bars — the input every short-term component needs — have only ad-hoc parquet caches under `runtime/cache/market_data`. The MVP should add one `PriceStore` (SQLite, same `CACHE_ROOT` pattern as the news store) that all agents read, fed by a provider-routing fetcher (IndianAPI for India, yfinance + Alpha Vantage for US).

5. **Backtesting must reuse the walk-forward discipline that already exists for LambdaMART.** The repo already enforces point-in-time correctness (PIT fundamentals, `as_of` evidence boundaries, walk-forward tests). The swing backtest harness extends that: replay the orchestrator at historical `as_of` dates against the PriceStore, score label→forward-return hit rates. No new backtesting framework dependency is needed for MVP.

---

## 2. Current state (code audit)

### 2.1 What exists and works

| Component | Location | State |
|---|---|---|
| Fundamental agent | `agents/fundamental/` | Complete: LambdaMART scorer, live feature builders (US + India), explanation engine, calibrator |
| Sentiment agent | `xmaf/state_machine/nodes/sentiment_node/` | Complete: news/social/transcript fusion, cascade classifiers, narrative |
| Regime classifier | `orchestration/regime/` | Complete: rules-based engine, feature builder, macro fetcher (FRED/US, `^INDIAVIX`/`^NSEI` for India) |
| Combiner | `orchestration/combiner/` | Complete: deterministic rules with 3 horizon policies, confidence assessment, label hysteresis, Ollama explanations |
| Orchestrator | `orchestration/graph.py` | Linear LangGraph: `fundamental → ingestion → regime → sentiment → combiner → report` (with no-langgraph fallback) |
| Ingestion (text) | `orchestration/nodes/ingestion_node.py` + `xmaf/connectors/` | Feeders: Exa, FMP, yfinance, Reddit, Alpaca; retry-with-longer-lookback; per-source status |
| News store | `data/news/store.py` | SQLite with checkpoints, fetch log, budget ledger |
| Ownership | `data/ownership/` | PIT schemas, SEC EDGAR (US), NSE (India), signals, overlays |
| Reports/UI | `orchestration/reports/`, `api.py`, `ui/` | Retail + analyst PDF/markdown layers, FastAPI + browser UI |
| Reserved (empty) | `agents/chart_analysis/`, `agents/macro/`, `agents/portfolio/`, `agents/risk/`, `xmaf/computational_engines/indicators.py` | Placeholders only |

### 2.2 Gaps blocking the MVP

- **No chart/technical analysis agent.** `indicators.py` is 0 lines. Short-term horizon has no price-action evidence at all.
- **No dedicated macro agent.** Regime classifier consumes a handful of series (DGS10, DGS2, FEDFUNDS, VIX) for classification, but nothing produces a macro *analysis* signal (inflation/rates/growth trajectory per market, sector sensitivity).
- **Linear graph.** All nodes always run; there is no horizon-conditional routing and no parallel fan-out of independent agents.
- **Fragmented price data.** Regime and model features each fetch/cache prices independently; no shared OHLCV store, no IndianAPI integration, no Alpha Vantage fallback.
- **No signal backtest.** `xmaf/backtesting/` holds only a sentiment post-trade audit and a weight engine — there is no end-to-end label→forward-return harness.
- **No risk output.** Combiner emits risk *warnings* as text, but no structured risk metrics (ATR stop distance, volatility bucket, liquidity) that a short-term user needs.

---

## 3. Target architecture overview

```text
                                ┌──────────────────────────────────────────────┐
                                │              DATA INGESTION LAYER            │
                                │                                              │
   IndianAPI ──┐                │  ProviderRouter ──► PriceStore (SQLite)      │
   yfinance ───┤                │        │           FundamentalStore (exists) │
   AlphaVantage┤──► Providers ──┤        │           NewsStore (exists)        │
   FMP ────────┤                │        │           OwnershipStore (exists)   │
   Exa ────────┤                │        └──► MacroStore (FRED/RBI series)     │
   FRED/RBI ───┘                │  freshness policy + budget ledger per source │
                                └──────────────────┬───────────────────────────┘
                                                   │  (all agents read stores,
                                                   │   never providers directly)
                     ┌─────────────────────────────┼──────────────────────────┐
                     │                    ORCHESTRATOR (LangGraph)             │
                     │                                                         │
                     │   ingestion_node (market-data + text, horizon-aware)    │
                     │        │                                                │
                     │        ├────────────┬───────────┬────────────┐          │
                     │        ▼            ▼           ▼            ▼          │
                     │   fundamental   sentiment    chart       macro          │
                     │   node          node         node (NEW)  node (NEW)     │
                     │   (skippable    │            │            │             │
                     │    intraday)    │            │            ▼             │
                     │        │        │            │        regime node       │
                     │        └────────┴─────┬──────┴────────────┘             │
                     │                       ▼                                 │
                     │                  risk node (NEW)                        │
                     │                       │                                 │
                     │                       ▼                                 │
                     │                 combiner node (horizon weight matrix)   │
                     │                       │                                 │
                     │                       ▼                                 │
                     │                  report node                            │
                     └─────────────────────────────────────────────────────────┘
                                                   │
                          ┌────────────────────────┴───────────────────┐
                          ▼                                            ▼
                   FastAPI + UI (exists)                    Backtest harness (NEW)
                   retail / analyst reports                 walk-forward replay over
                                                            PriceStore, hit-rate report
```

Design rules carried forward from the existing codebase:

- **Determinism first.** Every agent computes scores from structured data; LLMs narrate, they never score. Evidence digests, component hashes, and replay manifests extend to the new nodes.
- **One namespace.** All new code lives under `src/investment_research/`; no new source tree.
- **Stores between providers and agents.** Agents never call a provider directly; they read a store which the ingestion layer fills. This is already true for news and ownership — the MVP makes it true for prices and macro series.

---

## 4. Data ingestion layer (completing the in-progress work)

### 4.1 Provider routing

One `ProviderRouter` in `data/market/` resolves `(market, data_type)` to an ordered provider chain with fallback:

| Market | Data | Primary | Fallback 1 | Fallback 2 |
|---|---|---|---|---|
| INDIA | OHLCV daily | IndianAPI (`stock.indianapi.in` historical) | yfinance (`.NS`) | NSE bhavcopy store (exists) |
| INDIA | Quotes/company/shareholding | IndianAPI (`/stock`, corporate actions, shareholding) | screener_import store (exists) | — |
| US | OHLCV daily | yfinance | Alpha Vantage | FMP |
| US | OHLCV hourly (swing) | yfinance (730-day limit) | Alpha Vantage intraday | — |
| US | Fundamentals | FMP (exists) | yfinance | — |
| US/global | Macro series | FRED (exists) | — | — |
| INDIA | Macro series | RBI/FRED India series | — | — |
| Both | News/narrative | Exa via NewsStore (exists) | — | — |

Rationale: yfinance is free but unversioned scraping with real breakage history (multi-day outage after Yahoo's Jan-2025 redesign — [comparison](https://dev.to/pickuma/alpha-vantage-vs-yahoo-finance-api-free-market-data-for-side-projects-an-honest-comparison-411o)); Alpha Vantage is reliable but free tier is ~25 req/day ([review](https://tradingtoolshub.com/review/alpha-vantage/)) so it must be a fallback with a budget ledger, not a primary. IndianAPI covers prices, financials, shareholding, corporate actions, and news for NSE/BSE ([docs](https://indianapi.in/documentation/indian-stock-market)) and becomes the India primary, replacing symbol-suffix guesswork.

Each provider implements the same small interface (`fetch_ohlcv(symbol, interval, start, end)`, `fetch_quote`, `capabilities()`), mirroring the existing `xmaf/connectors/feeders/base.py` pattern. Per-provider status reporting reuses the `last_source_status` convention the ingestion node already consumes.

### 4.2 DB cache: `PriceStore`

SQLite at `CACHE_ROOT/market_bars.sqlite`, same pattern as `news_live.sqlite`:

- `bars(symbol, market, interval, ts, open, high, low, close, volume, provider, fetched_at)` with `PRIMARY KEY(symbol, interval, ts)`.
- `fetch_watermarks(symbol, interval, last_complete_ts, provider)` — incremental fetching, never re-buy history (same watermark idea as the news store).
- `provider_budget(provider, day, calls)` — enforce Alpha Vantage/IndianAPI quotas.
- Freshness policy per horizon: long-term tolerates day-old bars; swing requires bars complete through the previous session; a `stale` flag propagates into `ingestion_status` and ultimately confidence.

**Why SQLite and not DuckDB/TimescaleDB:** the deployment is a single-user localhost app; write volume is thousands of rows per run, not tick firehoses. SQLite keeps zero-ops parity with the existing news store, works under the existing `CACHE_ROOT` replay/manifest discipline, and is transactional for concurrent report workers. TimescaleDB is the right answer only when this becomes a hosted multi-user service ([time-series DB guidance](https://www.tigerdata.com/learn/time-series-database-what-it-is-how-it-works-and-when-you-need-one)); DuckDB is superior for large analytical scans but weaker for the many-small-upsert access pattern here. Revisit at productionization, keeping the store API stable so the swap is internal.

### 4.3 `MacroStore`

Small SQLite (or a table in the same DB) for FRED/RBI series snapshots: `series(series_id, market, ts, value, fetched_at)`. The regime `macro_fetcher` migrates to read through it; the macro agent reads the same table. One fetch, two consumers.

### 4.4 Ingestion node changes

`ingestion_node` becomes market-data-aware: alongside the text corpus it ensures PriceStore coverage for the run's tickers + benchmark/VIX symbols for the requested intervals (daily always; hourly when `horizon == short_term`), recording per-symbol status. Regime's `market_data.py` switches from its private parquet cache to the PriceStore.

---

## 5. Agent layer

### 5.1 Chart analysis agent (NEW — `agents/chart_analysis/`)

The core of the short-term product. Internal structure mirrors the fundamental agent, and the analytical split follows QuantAgent's four-way decomposition (indicators / patterns / trend / risk), which outperformed monolithic prompting at short horizons ([QuantAgent](https://arxiv.org/html/2509.09995v3)):

```text
agents/chart_analysis/
├── indicator_engine.py     # deterministic: RSI(14), MACD(12,26,9), EMA20/50/200,
│                           # Bollinger(20,2), ATR(14), ADX, OBV, volume z-score,
│                           # 52w high/low distance — pandas over PriceStore bars
├── pattern_detector.py     # deterministic: swing highs/lows, support/resistance
│                           # levels, gap detection, simple structures (higher-highs/
│                           # higher-lows, range, breakout-with-volume)
├── trend_classifier.py     # deterministic: multi-timeframe trend state
│                           # (daily + hourly), slope/regression, MA alignment
├── score_engine.py         # maps indicator/pattern/trend states to a 0–100
│                           # technical score + labeled evidence contributions
│                           # (same ScoreContribution shape the combiner uses)
├── llm_narrative.py        # optional Ollama narration of the computed evidence,
│                           # same pattern as fundamental llm_explanation.py
├── schemas.py              # ChartAgentOutput: score, trend states, key levels,
│                           # signals[], confidence, evidence digest
└── runner.py               # ties it together per ticker
```

Implementation notes: populate `xmaf/computational_engines/indicators.py` with the pure indicator math (it is the designated home and is importable from both the agent and backtester); use pandas directly rather than TA-Lib (C dependency, install friction) — `pandas-ta` is acceptable if maintenance state is verified at build time. Confidence degrades explicitly with bar staleness and history depth (e.g., <200 sessions → no EMA200 evidence, capped confidence). Output is fully deterministic given the same bars → evidence digest and replay work unchanged.

### 5.2 Macro agent (NEW — `agents/macro/`)

Distinct from the regime classifier: regime answers "what state is the market in" (RISK_ON/OFF, vol buckets) for gating; the macro agent answers "what is the macro trajectory and what does it mean for this market/sector." Scope for MVP is deliberately thin:

- Inputs from MacroStore: rates level + 3m change, yield-curve slope, inflation trend (CPI), currency (USDINR for India), crude (India-sensitive).
- Deterministic scoring of each series into direction/impact states; per-sector sensitivity map (rate-sensitivity, oil-sensitivity) applied to the run's tickers.
- Output `MacroAgentOutput`: market-level macro score, per-ticker sector adjustment (bounded, e.g. ±3 points), narrative bullets.
- LLM use: narration only, consistent with the finding that macro pipelines gain from explicit regime/series conditioning rather than free-form LLM forecasting ([sector allocation study](https://arxiv.org/html/2503.09647v5)).

The regime node consumes MacroStore too, and the macro agent's output feeds both the combiner (small score adjustment + warnings) and the report (macro context section).

### 5.3 Risk node (NEW — `agents/risk/` + `orchestration/nodes/risk_node.py`)

Deterministic post-analysis aggregation, before the combiner:

- Per ticker: ATR-based volatility bucket and suggested stop distance (swing), max drawdown over lookback, liquidity check (median traded value; flags illiquid Indian small caps), gap risk, correlation of the picked set to the benchmark.
- Consumes chart + fundamental + regime outputs; emits `RiskAssessment` per ticker with structured fields the combiner turns into confidence caps and the report renders as a risk panel. Position sizing stays out of the MVP (advice-product boundary), but stop distance and volatility bucket are in — a swing recommendation without them is not actionable.

### 5.4 Existing agents — required changes

- **Fundamental:** unchanged for long-term. For short-term it is *context only* (quality/valuation flag, earnings-date proximity warning) and its node becomes skippable-by-config to keep swing runs fast.
- **Sentiment:** already horizon-relevant (lookback already configurable). Short-term runs use a tighter lookback (3–5 days) and event-class emphasis; long-term keeps 7+.
- **Regime:** unchanged logic; reads from PriceStore/MacroStore instead of private caches.

---

## 6. Orchestrator and combiner changes

### 6.1 Graph (`orchestration/graph.py`)

Move from a fixed linear chain to horizon-conditional routing with a parallel analysis fan-out:

```python
ingestion → (fan-out) fundamental | sentiment | chart | macro
          → regime (after macro)
          → risk → combiner → report
```

- LangGraph conditional edges keyed on `state["horizon"]`: `long_term` runs all agents; `short_term` runs chart + sentiment + macro + regime with fundamental in context-mode; the `_SimpleCompiledGraph` fallback keeps a topologically-sorted sequential list so the no-langgraph path still works.
- `StockOrchestratorState` gains: `price_bars` (per symbol/interval handles into PriceStore), `chart_outputs`, `macro_output`, `risk_assessments`, `precomputed_*` variants for tests, and `market_data_status`.
- Each new node follows the existing node contract: copy state, append diagnostics, never raise (per-ticker errors into `errors`), record component hash + evidence digest.

### 6.2 Combiner horizon weight matrix

Replace the current additive-adjustment-only scheme with an explicit base-score blend per horizon, keeping all existing modifiers (sentiment adjustments, regime adjustments, label hysteresis, confidence assessment) on top:

| Component | long_term | short_term (swing) | intraday (post-MVP) |
|---|---|---|---|
| Fundamental score | 0.60 | 0.15 | 0.00 |
| Chart/technical score | 0.10 | 0.45 | 0.60 |
| Sentiment | 0.15 | 0.25 | 0.20 |
| Macro adjustment | 0.15 | 0.15 | 0.20 |

Weights live in a config dataclass (`combiner/horizon_policy.py`), not scattered constants, so backtesting can sweep them. When a component is missing, its weight redistributes proportionally and confidence drops — same convention as `aggregate_sentiment_score` today. Chart-vs-fundamental conflict (e.g., strong fundamentals, broken trend) becomes an explicit `modifier` + confidence cap rather than silent averaging, following TradingAgents' finding that surfacing analyst disagreement beats naive aggregation ([TradingAgents](https://arxiv.org/abs/2412.20138)).

Short-term labels also change vocabulary: swing output is `BUY / WATCHLIST / AVOID` plus entry-zone, stop, and invalidation level sourced from the chart agent's key levels — not the long-term `STRONG BUY … HOLD` scale.

### 6.3 Reports and API

- Report layers gain a technical section (trend states, key levels, indicator table) and a risk panel; retail wording rules in `reports/terminology.py` extend to technical vocabulary.
- API: `--horizon short_term` already exists end-to-end; add `interval`/`lookback` options and expose chart evidence in the analyst appendix. UI gets a horizon toggle (it already passes horizon through).

---

## 7. Swing backtesting harness (NEW — `backtesting/`)

Purpose: validate that short-term labels have edge before the MVP ships, and give a permanent regression harness for weight changes.

- **Method:** walk-forward orchestrator replay. For each historical `as_of` date in the test window, run the graph in replay mode (infrastructure exists: `replay_mode`, manifests, PIT stores) against PriceStore bars truncated at `as_of`, record the label + levels, then score against realized forward returns (5/10/20 sessions).
- **Metrics:** hit rate per label, average forward return per label bucket, distribution vs. benchmark, stop-hit frequency, and label-churn (hysteresis effectiveness). Report as a markdown/PDF artifact like existing peer-review reports.
- **Look-ahead discipline:** bars, news watermarks, and fundamentals all already carry timestamps; the harness must only read stores through the `as_of` boundary — the same rule `ingestion_node._as_of_boundary` enforces today. This is the single most common failure in published LLM-trading results ([Look-Ahead-Bench](https://arxiv.org/pdf/2601.13770)), so it is a hard requirement, not a nice-to-have.
- **Reuse:** `tests/test_lambdamart_walk_forward.py` establishes the walk-forward pattern; `xmaf/backtesting/weight_engine.py` and `post_trade_audit.py` fold in as the sentiment-component audit. Weight-matrix sweeps run through the same harness.
- **Not in MVP:** portfolio-level simulation, transaction-cost modeling, execution. This is a signal-quality harness, not a trading simulator.

---

## 8. Build plan (phased)

| Phase | Deliverable | Depends on |
|---|---|---|
| **P1 — Data layer** | ProviderRouter + IndianAPI/AlphaVantage providers, PriceStore + watermarks + budget ledger, MacroStore; regime migrated to stores; ingestion_node market-data-aware | — |
| **P2 — Chart agent** | indicator_engine (fills `xmaf/computational_engines/indicators.py`), pattern/trend, score_engine, schemas, runner + `chart_node`; unit tests with fixture bars | P1 |
| **P3 — Macro + risk** | Macro agent + node; risk node with ATR stops/liquidity/vol buckets | P1 |
| **P4 — Orchestrator/combiner** | Conditional graph + fan-out, state extensions, horizon weight matrix, swing label vocabulary, conflict modifiers | P2, P3 |
| **P5 — Backtest harness** | Walk-forward replay over PriceStore, hit-rate/forward-return report, weight sweep | P4 |
| **P6 — Reports/UI/API** | Technical + risk report sections, analyst appendix evidence, UI horizon toggle polish | P4 |

Each phase lands with tests in the existing `tests/` conventions (fixture-driven, deterministic, no live calls in CI; live acceptance tests gated like `test_exa_live_acceptance.py`).

---

## 9. Alternatives considered and rejected

- **Separate short-term pipeline/repo** — rejected: duplicates state, replay, label policy, and reporting; contradicts the worktree's design rule.
- **LLM-computed technicals (feed bars or chart images to the model)** — rejected for scoring: non-deterministic, unreplayable, and benchmark evidence favors structured-indicator input; vision-based chart reading (FinVision-style) is a research add-on, not MVP ([FinVision](https://arxiv.org/pdf/2411.08899)).
- **TA-Lib dependency** — rejected: C build friction across macOS/CI; pandas implementations of the ~10 needed indicators are trivial and testable.
- **DuckDB/TimescaleDB for the cache** — deferred: wrong ops profile for a single-user localhost MVP; store API designed so the backend can swap later.
- **Debate-style multi-LLM researcher/trader layers (TradingAgents bull/bear researchers)** — deferred: high token cost and latency for marginal MVP value; the deterministic combiner + conflict modifiers capture the disagreement signal cheaply. Revisit for a premium analyst tier.
- **Full trading simulator (vectorbt/backtrader)** — deferred: MVP needs signal validation, not execution simulation; adding a framework now would couple the product to an execution model it doesn't have.

## 10. Risks and open questions

- **IndianAPI depth/quotas:** historical-bar depth, symbol coverage vs. Nifty 500, and rate limits need a P1 spike before committing the router defaults; NSE bhavcopy store remains the deep-history fallback.
- **Hourly US data:** yfinance hourly history is capped (~730 days) and Alpha Vantage free intraday is thin — swing MVP is designed daily-first with hourly as enrichment, so this degrades gracefully.
- **Weight matrix is a prior, not a result:** the P5 backtest exists precisely to correct the 6.2 defaults; treat them as starting values.
- **Sentiment recall for India** remains gated on the name-based retrieval work in `Exa_News_And_Quant_Data_Plan.md`; short-term sentiment quality inherits that dependency.

## 11. Sources

- [TradingAgents: Multi-Agents LLM Financial Trading Framework (arXiv:2412.20138)](https://arxiv.org/abs/2412.20138) · [repo](https://github.com/tauricresearch/tradingagents)
- [QuantAgent: Price-Driven Multi-Agent LLMs for High-Frequency Trading (arXiv:2509.09995)](https://arxiv.org/html/2509.09995v3)
- [FinVision: A Multi-Agent Framework for Stock Market Prediction (arXiv:2411.08899)](https://arxiv.org/pdf/2411.08899)
- [Leveraging LLMs for Top-Down Sector Allocation (arXiv:2503.09647)](https://arxiv.org/html/2503.09647v5)
- [Look-Ahead-Bench: look-ahead bias in point-in-time LLMs for finance (arXiv:2601.13770)](https://arxiv.org/pdf/2601.13770)
- [IndianAPI Indian Stock Market API documentation](https://indianapi.in/documentation/indian-stock-market)
- [Alpha Vantage vs Yahoo Finance — honest comparison (DEV)](https://dev.to/pickuma/alpha-vantage-vs-yahoo-finance-api-free-market-data-for-side-projects-an-honest-comparison-411o)
- [Alpha Vantage review: pricing and free limits (2026)](https://tradingtoolshub.com/review/alpha-vantage/)
- [Time-series database guidance (TigerData/Timescale)](https://www.tigerdata.com/learn/time-series-database-what-it-is-how-it-works-and-when-you-need-one)
