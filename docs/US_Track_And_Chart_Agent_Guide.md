# US Data Track & Chart Analysis Agent — Implementation Guide

**Date:** 2026-08-08 (v2 — provider set constrained to Alpha Vantage free tier + yfinance; FMP dropped)
**Audience:** engineer owning the **US market data provider** and the **chart analysis agent**
**Companion doc:** `India_Data_Ingestion_Layer_Implementation_Plan.md` (India/IndianAPI track)
**Parent:** `MVP_Full_Architecture_Plan.md`
**Status:** Proposal for review — no implementation started.

This doc defines (a) the **shared platform contract** both market tracks build against, (b) the **US provider** work under the Alpha Vantage + yfinance constraint, (c) the **OHLC dataset acquisition strategy** for chart analysis and the screener, and (d) the **chart analysis agent** spec. The chart agent is market-neutral — it serves both India and US — so it lives outside either provider track.

---

## 1. Verdict first

**1. Alpha Vantage's free tier cannot supply price history. Not "poorly" — at all.** Two limits compound: 25 requests/day (5/min), and **`outputsize=full` is premium-only**, so a free key gets a maximum of **100 data points per call**. 100 daily bars is under five months — less than the 200 sessions EMA200 requires. Alpha Vantage is not a backfill source and must not be planned as one.

**2. Therefore yfinance is the sole bulk OHLC source for the US — for backfill *and* daily updates.** That is a single point of failure with a documented breakage history (Yahoo's January 2025 page redesign broke the library for four days) and known bulk-download gaps and OHLC discrepancies. This is a real constraint, not a detail. The engineering response is in verdict 4.

**3. Alpha Vantage's genuine, irreplaceable value is `LISTING_STATUS`.** One CSV call returns **every active US symbol**, and with `state=delisted`, **every delisted one**. It works even on the demo key. yfinance has no universe-listing capability whatsoever — you cannot ask it "what tickers exist". So Alpha Vantage becomes the **symbol master and survivorship-bias fix**, which is precisely the thing yfinance cannot do. Budget-wise it costs 2 calls out of 25, run weekly.

**4. Spend the remaining ~23 calls/day on data-quality auditing, and make that a first-class component.** With one bulk source and no fallback, silent corruption is the top risk. A rotating daily sample of ~20 symbols fetched from Alpha Vantage (`compact` = 100 recent sessions, plenty for a diff) and compared against the yfinance bars in the database turns the most restrictive limit in the stack into the mechanism that protects it. Divergence beyond tolerance raises an alert and flags affected symbols as suspect. Without this, a yfinance regression reaches users as a wrong recommendation.

**5. Dropping FMP costs nothing in code.** FMP is already a *fallback* everywhere it appears — `live_runner.py` documents the precedence as "yfinance → FMP Stable → Screener import", and `FMPStableClient.from_environment()` returns `None` without a key. **Unsetting `FMP_API_KEY` is the entire change.** I'd leave the code in place rather than deleting it: it costs nothing dormant and preserves the option. What it *does* cost is that yfinance no longer has a fallback — every yfinance gap is now a hard gap, which is the other half of why verdict 4 matters.

**6. The screener is why the platform runs on PostgreSQL.** Per-ticker reports read a few symbols deeply; the screener reads every symbol shallowly and filters — "RSI < 30 AND P/E < 20 AND sector = X, ranked by Y". A nightly-rebuilt snapshot table with indexes on the filter columns answers that in milliseconds.

**7. Build the chart agent deterministic-first.** Indicators, patterns, and trend states are computed numerically; the LLM only narrates. Same split the fundamental agent already uses, keeps evidence digests and replay meaningful, and matches what the literature found beats monolithic prompting at short horizons.

---

## 2. Shared platform contract

Both market tracks and every agent build against this. **Read this before writing code** — deviating here is what makes the two tracks collide.

### 2.1 The layering rule

```
providers/  →  (write)  →  store  →  (read)  →  repositories/  →  agents, screener, API
```

**Agents import from `data/store/repositories`. Agents never import from `data/providers`.** Enforced in review, ideally by a test that greps for forbidden imports.

This is what lets you build `providers/us/` while the India track builds `providers/india/`, both writing the same tables, with no merge conflicts in agent code — and what makes a future provider swap a one-file change.

### 2.2 Package layout

Mirror exactly; the India track uses the identical shape.

```
src/investment_research/
├── data/
│   ├── store/                       # SHARED — coordinate before changing
│   │   ├── engine.py                # SQLAlchemy engine/session, PID-aware (see 2.5)
│   │   ├── base.py                  # Base, TimestampMixin, ProvenanceMixin
│   │   ├── models/
│   │   │   ├── symbol.py            # SymbolMaster
│   │   │   ├── prices.py            # PriceBar, IndexLevel, ValuationPoint
│   │   │   ├── company.py           # CompanySnapshot, FinancialStatementPeriod, ...
│   │   │   ├── screener.py          # ScreenerSnapshot            (YOU own)
│   │   │   ├── quality.py           # QualityAudit                (YOU own)
│   │   │   └── ops.py               # RawPayload, FetchWatermark, ProviderBudget, FetchLog
│   │   ├── repositories/
│   │   │   ├── price_repository.py  # SHARED
│   │   │   ├── company_repository.py
│   │   │   ├── symbol_repository.py
│   │   │   └── screener_repository.py                            # YOU own
│   │   └── migrations/              # Alembic
│   ├── providers/
│   │   ├── base.py                  # SHARED provider protocol
│   │   ├── india/                   # other track
│   │   └── us/                      # ← YOUR TRACK
│   │       ├── yfinance_us.py       # bulk bars + fundamentals
│   │       ├── alphavantage.py      # LISTING_STATUS + QA sampling
│   │       └── parsers/
│   └── ingestion/
│       ├── coordinator_base.py      # SHARED
│       ├── india_coordinator.py     # other track
│       ├── us_coordinator.py        # ← YOUR TRACK
│       └── quality_auditor.py       # ← YOUR TRACK (see §3.4)
└── agents/
    └── chart_analysis/              # ← YOUR TRACK (market-neutral)
```

### 2.3 Core table you will read and write

**`price_bars` is the shared contract — do not change its columns without agreeing with the India track.**

```python
class PriceBar(Base, ProvenanceMixin):
    __tablename__ = "price_bars"
    symbol   = mapped_column(String(32), primary_key=True)
    interval = mapped_column(String(8),  primary_key=True)   # 1d | 1h
    ts       = mapped_column(TIMESTAMP(timezone=True), primary_key=True)
    market   = mapped_column(String(8))                      # US | INDIA
    open  = mapped_column(Numeric(18, 4)); high  = mapped_column(Numeric(18, 4))
    low   = mapped_column(Numeric(18, 4)); close = mapped_column(Numeric(18, 4), nullable=False)
    prev_close = mapped_column(Numeric(18, 4))
    adj_open = mapped_column(Numeric(18, 4)); adj_high = mapped_column(Numeric(18, 4))
    adj_low  = mapped_column(Numeric(18, 4)); adj_close = mapped_column(Numeric(18, 4))
    adj_factor = mapped_column(Numeric(18, 8))
    volume = mapped_column(Numeric(20, 2)); turnover = mapped_column(Numeric(24, 2))
    delivery_qty = mapped_column(Numeric(20, 2))   # India only; NULL for US
    delivery_pct = mapped_column(Numeric(8, 4))    # India only
    has_ohlc     = mapped_column(Boolean, default=False, nullable=False)
    is_adjusted  = mapped_column(Boolean, default=False, nullable=False)
    quality_flag = mapped_column(String(16))       # OK | SUSPECT | UNVERIFIED  (see §3.4)
    __table_args__ = (
        Index("ix_bars_symbol_interval_ts_desc", "symbol", "interval", ts.desc()),
        Index("ix_bars_market_interval_ts", "market", "interval", "ts"),
    )
```

`ProvenanceMixin` supplies `source`, `source_version`, `fetched_at`, `schema_version`, `raw_payload_id`, `parse_warnings` (JSONB) on every table.

`has_ohlc` exists because the India track has close-only series from IndianAPI. Your bars are always `has_ohlc=True`, but the chart agent must honour the flag since it runs on both markets. `quality_flag` is your addition — see §3.4.

### 2.4 Provider protocol

```python
class MarketDataProvider(Protocol):
    name: str
    def capabilities(self) -> ProviderCapabilities: ...
    def fetch_bars(self, symbols: list[str], interval: str,
                   start: datetime, end: datetime) -> BarFetchResult: ...
    def fetch_symbols(self) -> list[SymbolRecord]: ...
```

`BarFetchResult` carries `bars`, `per_symbol_status` (`loaded` | `empty` | `error` + `reason`), and `provider_cost` (calls consumed). Per-symbol failures never raise — they land in status, matching the shape `orchestration/nodes/ingestion_node.py` already consumes.

**Field-level source precedence, not row replacement.** US: `yfinance > alphavantage_audit`. A lower-precedence source must never blank a field it doesn't carry. Implement the merge once, in the repository, for both markets.

### 2.5 Engine and session management — a real trap

`api.py` runs report jobs in a **spawned worker process**. SQLAlchemy engines hold connection pools that must not cross a process boundary. `store/engine.py` exposes `get_session()` that detects a PID change and calls `engine.dispose()` first. Every worker entry point goes through it.

Config: `STOCKSTART_PG_DSN`, `STOCKSTART_PG_POOL_SIZE`. Tests use a throwaway schema or `pytest-postgresql`; live tests are env-gated like `tests/test_exa_live_acceptance.py`.

### 2.6 Conventions inherited from the codebase

- **Determinism.** Same inputs → same outputs → same evidence digest. No wall-clock or randomness in scoring paths. See `tests/test_ingestion_determinism.py`.
- **Point-in-time.** Reads filter `ts <= as_of` using the inclusive-UTC boundary logic in `ingestion_node._as_of_boundary`. Fundamentals filter on `publication_date`, never `period_end`.
- **Status vocabulary.** `loaded` | `provided` | `empty` | `stale` | `error`. Market-closed empty responses are `empty`, not `error`.
- **Kill switches.** `INVESTMENT_RESEARCH_ENABLE_<PROVIDER>`, mirroring `INVESTMENT_RESEARCH_ENABLE_EXA`.
- **Raw payloads persisted before parsing**, keyed by `(endpoint, request_hash)`, with a TTL. Re-parsing must never re-spend a call — this matters far more now that you have 25/day.
- **Paths through `paths.py`.** Never hard-code a directory. (The India bhavcopy script hard-codes one and it caused a real bug.)

---

## 3. US provider implementation

### 3.1 Source allocation

| Need | Source | Why |
|---|---|---|
| **Symbol universe (active)** | **Alpha Vantage `LISTING_STATUS`** | One CSV call for every US symbol. yfinance cannot do this at all |
| **Delisted symbols** | **Alpha Vantage `LISTING_STATUS&state=delisted`** | The survivorship-bias fix. One more call |
| Daily OHLCV backfill | **yfinance** (`yf.download`, batched, `threads=True`) | Only viable bulk source under this constraint |
| Daily OHLCV updates | **yfinance** | Same |
| Hourly bars (swing watchlist) | **yfinance** (`interval="1h"`, ~730-day cap) | Same |
| Split/dividend adjustment | **yfinance** (`auto_adjust=False`, keep both raw and adjusted) | Store raw in `open/high/low/close`, adjusted in `adj_*` |
| Fundamentals | **yfinance** (`Ticker.financials`, `.balance_sheet`, `.cashflow`, `.quarterly_*`, `.info`) | Already the default client in `FundamentalIngestionService._resolve_client()` |
| Benchmarks / volatility | **yfinance** (`SPY`, `^GSPC`, `^VIX`, sector SPDRs) | Regime classifier already uses `SPY`/`^VIX` — keep symbols stable |
| **Data-quality audit** | **Alpha Vantage `TIME_SERIES_DAILY(_ADJUSTED)`, `outputsize=compact`** | ~20 symbols/day rotating sample vs. stored yfinance bars (§3.4) |
| News / sentiment | Exa + existing feeders — **unchanged, out of scope for this constraint** | Confirm if that assumption is wrong |

### 3.2 Alpha Vantage budget plan (25 calls/day)

| Purpose | Frequency | Calls |
|---|---|---|
| `LISTING_STATUS` (active) | weekly | 1 |
| `LISTING_STATUS&state=delisted` | monthly | ~0.03/day |
| QA sample (§3.4) | daily | 20 |
| Reserve for incident investigation | as needed | ~4 |

Enforce it in code with the shared `ProviderBudget` table — a hard local counter, since Alpha Vantage's over-limit response is a JSON *note*, not an HTTP error code. **Parse the response body for the rate-limit note and treat it as a failure**; a naive client will happily store the note as data. This is the classic Alpha Vantage bug.

### 3.3 yfinance specifics that will bite you

- **Batch with `yf.download(tickers, threads=True)`**, but chunk conservatively (start ~50–100 symbols) and back off exponentially. Large batches are exactly where the documented silent gaps appear.
- **Verify per-symbol completeness after every batch.** yfinance returns a partially-populated frame rather than an error when some symbols fail. Compare returned session counts against the exchange calendar and mark shortfalls `empty`, never as data.
- **`auto_adjust=False`** and store both raw and adjusted, mirroring how the India bhavcopy store separates them. Adjusted-only makes historical highs/lows non-comparable to reported levels.
- **Multi-index column handling**: multi-ticker downloads return a MultiIndex. `data/fundamental/india_bhavcopy_stores.normalize_external_price_history` already flattens these — reuse it rather than re-solving.
- **Delisted symbols** often return empty from yfinance even though Alpha Vantage lists them. Record the attempt and the emptiness; don't silently drop the symbol, or you reintroduce the survivorship bias you just fixed.
- **No SLA, no versioned API.** Pin the yfinance version, and treat a library upgrade as a change requiring the full backfill re-run test.

### 3.4 Data quality assurance — first-class, not an afterthought

With one bulk source and no fallback, this is the component that keeps the product honest.

**`quality_auditor.py`, run daily after the update job:**

1. Pick ~20 symbols by rotation, weighted toward the watchlist and toward symbols whose bars feed active reports.
2. Fetch `TIME_SERIES_DAILY_ADJUSTED&outputsize=compact` from Alpha Vantage (100 recent sessions).
3. Diff against stored yfinance bars on close, high, low, and volume over the overlap.
4. Write a `QualityAudit` row: symbol, date range, compared field counts, max/mean absolute deviation, verdict.
5. Set `PriceBar.quality_flag`: `OK` when within tolerance, `SUSPECT` on divergence beyond it, `UNVERIFIED` for never-sampled symbols.
6. Alert on any `SUSPECT`, and on structural anomalies that need no second source at all: zero-volume sessions on a liquid name, `high < low`, close outside the day's range, a gap in the session calendar, a >50% single-day move without a corresponding split.

Tolerances: prices within 0.5% (dividend/split-adjustment timing differs legitimately between vendors), volume within 5% (consolidated-tape aggregation differs). Tune from the first fortnight of data rather than guessing — record the observed distribution before setting thresholds.

The structural checks in step 6 are worth more than the sampling: they need no API budget, run over every symbol every day, and catch the failure modes that actually occur.

### 3.5 Backfill plan

Target: **5 years of daily bars across the active + delisted US universe**, plus 2 years hourly for the swing watchlist.

1. Build `symbol_master` from Alpha Vantage `LISTING_STATUS` (both states). Retain `status`, `exchange`, `assetType`, `ipoDate`, `delistingDate`.
2. Filter to equities and ETFs on major exchanges; exclude OTC unless the product wants it.
3. Chunk symbols and walk the range with `yf.download(..., auto_adjust=False, threads=True)`.
4. Upsert via `INSERT … ON CONFLICT (symbol, interval, ts) DO UPDATE`, batched, with field-level precedence.
5. Record a watermark per `(symbol, interval)`; the daily job resumes from it.
6. **Assert non-empty output per year per exchange.** A silently empty year is exactly the failure mode that left the India bhavcopy store empty — add the assertion before you need it.
7. Run the structural checks (§3.4 step 6) over the whole backfill before declaring it done.

Then steady state: one incremental job after each US close → structural checks → QA sample → screener rebuild.

---

## 4. Screener feature — data design

The screener needs the whole universe filterable on technical and fundamental criteria, fast. Do **not** compute indicators per request across thousands of symbols.

**`screener_snapshot`** — one row per symbol, rebuilt nightly after the daily update:

```python
class ScreenerSnapshot(Base, ProvenanceMixin):
    __tablename__ = "screener_snapshot"
    symbol = mapped_column(String(32), primary_key=True)
    market = mapped_column(String(8),  primary_key=True)
    as_of  = mapped_column(Date, nullable=False)
    # price / liquidity
    close = ...; volume = ...; turnover = ...
    pct_change_1d = ...; pct_change_5d = ...; pct_change_1m = ...
    pct_change_3m = ...; pct_change_6m = ...; pct_change_1y = ...
    median_turnover_20d = ...
    # technicals — from the chart agent's indicator engine, same code, no duplication
    rsi_14 = ...; macd = ...; macd_signal = ...; macd_hist = ...
    ema_20 = ...; ema_50 = ...; ema_200 = ...
    atr_14 = ...; atr_pct = ...; adx_14 = ...
    bb_upper = ...; bb_lower = ...; bb_pct = ...
    dist_52w_high_pct = ...; dist_52w_low_pct = ...
    volume_zscore_20d = ...
    trend_state   = mapped_column(String(16))       # UPTREND | DOWNTREND | RANGE
    above_ema_200 = mapped_column(Boolean)
    # fundamentals — latest PIT-valid values
    pe = ...; pb = ...; ev_ebitda = ...; roe = ...; debt_equity = ...
    revenue_growth_yoy = ...; eps_growth_yoy = ...; market_cap = ...
    sector = mapped_column(String(64)); industry = mapped_column(String(128))
    # pipeline scores when available
    fundamental_score = ...; technical_score = ...
    data_quality = mapped_column(Numeric(5, 2))
    has_ohlc     = mapped_column(Boolean, nullable=False)
    quality_flag = mapped_column(String(16))
```

Index the columns users filter on (`sector`, `market`, `market_cap`, `rsi_14`, `pe`, `trend_state`, `median_turnover_20d`). A screen becomes plain SQL — the reason the platform is on Postgres rather than a document store.

Three rules that keep it honest:

- **Reuse the chart agent's indicator engine.** If the screener computes RSI differently from the chart agent, users get a screener hit the report then contradicts. One implementation, called from both. Add a test asserting parity on a sample.
- **`has_ohlc = False` rows are excluded from ATR/pattern-dependent filters** — not silently approximated. Surface as reduced coverage in the UI.
- **`quality_flag = 'SUSPECT'` rows are excluded or badged.** A screener that surfaces known-bad data is worse than one with smaller coverage.

Optional later: `screener_snapshot_history` (same shape, partitioned by `as_of`) so screens can be backtested. Cheap now, expensive to reconstruct later.

---

## 5. Chart analysis agent

Market-neutral. Reads `price_repository`, never a provider. Structure mirrors `agents/fundamental/`.

```
agents/chart_analysis/
├── indicator_engine.py     # deterministic indicator math (5.1)
├── pattern_detector.py     # swing points, S/R levels, gaps, breakouts, structures
├── trend_classifier.py     # multi-timeframe trend state, slope, MA alignment
├── level_engine.py         # entry zone, stop, invalidation, R:R
├── score_engine.py         # 0–100 technical score + ScoreContribution list
├── llm_narrative.py        # optional Ollama narration of computed evidence
├── schemas.py              # ChartAgentOutput
├── runner.py
└── tests/
```

Put the pure indicator math in `xmaf/computational_engines/indicators.py` — the designated home, currently an empty file, importable by the chart agent, the screener builder, and the backtester without pulling in agent code.

### 5.1 Indicators (MVP set)

RSI(14), MACD(12,26,9), EMA 20/50/200, SMA 50/200, Bollinger(20,2), ATR(14), ADX(14), OBV, 20-day volume z-score, 52-week high/low distance, realized volatility (20d), max drawdown (60d).

Implement in pandas. **Do not add TA-Lib** — C build friction across macOS and CI for ten functions that are a few lines each and need unit tests regardless. `pandas-ta` only if you verify its maintenance state at build time.

Every indicator declares a minimum-history requirement. Below it the value is `None` with a recorded reason — EMA200 on 120 sessions is absent, not "roughly right". Confidence degrades explicitly, the same way the India feature builder marks delivery features unavailable rather than imputing them.

### 5.2 Output contract

```python
@dataclass
class ChartAgentOutput:
    ticker: str
    as_of: str
    technical_score: float                 # 0–100
    confidence: str                        # HIGH | MEDIUM | LOW
    trend_daily: str                       # UPTREND | DOWNTREND | RANGE
    trend_hourly: str | None
    key_levels: KeyLevels                  # support[], resistance[], entry_zone, stop, invalidation
    signals: list[TechnicalSignal]
    score_contributions: list[ScoreContribution]   # shape the combiner already consumes
    indicator_values: dict[str, float | None]
    warnings: list[str]
    data_coverage: DataCoverage            # bars_used, first_ts, last_ts, has_ohlc,
                                           # staleness_days, quality_flag
    evidence_digest: str
```

`score_contributions` deliberately reuses the type in `orchestration/combiner/schemas.py` so the combiner treats technical evidence exactly like fundamental evidence — no special-casing. `data_coverage.quality_flag` propagates §3.4 into the report, so a `SUSPECT` symbol produces a visible caveat rather than a confident wrong call.

### 5.3 Node integration

`orchestration/nodes/chart_node.py`, following the existing node contract: copy state, never raise (per-ticker errors into `errors`), append diagnostics, record component hash and evidence digest. State gains `chart_outputs: Dict[str, ChartAgentOutput]` and `precomputed_chart_outputs` for tests.

Combiner weights (starting values from `MVP_Full_Architecture_Plan.md` §6.2 — priors to be corrected by the backtest, not results):

| Component | long_term | short_term |
|---|---|---|
| Fundamental | 0.60 | 0.15 |
| **Chart** | **0.10** | **0.45** |
| Sentiment | 0.15 | 0.25 |
| Macro | 0.15 | 0.15 |

### 5.4 What the agent must not do

- **Never call an LLM to compute an indicator, read a chart image, or produce a level.** Non-deterministic and unreplayable; scoring paths must be reproducible for evidence digests and replay to mean anything. Narration only.
- **Never treat a vendor's technical opinion as input.** IndianAPI returns `stockTechnicalData`, `activeStockTrends`, `riskMeter`. Store as cross-checks; feeding them in makes the agent a function of an opaque third party.
- **Never approximate high/low from close** when `has_ohlc=False`. Return absent values and degrade confidence.

---

## 6. Phases and division of labour

| Phase | Your track | Depends on |
|---|---|---|
| **U0 — Spike (0.5d)** | Confirm AV free-tier limits against a real key (25/day, `outputsize=full` rejected); pull `LISTING_STATUS` both states and count symbols; measure yfinance batch reliability at 50/100/200 symbols; capture fixtures | — |
| **U1 — Store foundation** | **Joint with India track.** Agree `PriceBar`, `SymbolMaster`, `ProvenanceMixin`, repository signatures, Alembic baseline. **Do this together in one sitting — the only hard coupling between tracks** | — |
| **U2 — Providers** | `alphavantage.py` (LISTING_STATUS, QA fetch, rate-note detection, hard budget), `yfinance_us.py` (batched bars, completeness verification, MultiIndex flattening) | U1 |
| **U3 — Symbol master** | Universe from LISTING_STATUS incl. delisted; exchange/assetType filtering; weekly refresh | U2 |
| **U4 — Backfill** | 5y daily across active + delisted; watermarks; per-year assertions; structural checks over the result | U3 |
| **U5 — Quality auditor** | Structural checks, AV sampling, `QualityAudit` model, `quality_flag` propagation, alerting | U4 |
| **U6 — Indicator engine** | `xmaf/computational_engines/indicators.py` + unit tests on fixture bars | U1 |
| **U7 — Chart agent** | pattern/trend/level/score engines, schemas, runner, `chart_node` | U4, U6 |
| **U8 — Screener** | `screener_snapshot` model, nightly builder reusing U6, `screener_repository`, API endpoint | U4, U6 |
| **U9 — Daily job + ops** | Incremental update, CLI (`us backfill`, `us daily`, `screener rebuild`, `quality audit`, `status`, `budget`), `.env.example` | U4, U5, U8 |
| **U10 — Verification** | Determinism test; PIT test; backfill re-run test (0 changed rows); AV rate-note-as-data test; indicator parity test (screener vs chart agent); env-gated live acceptance | all |

**Coordination points with the India track — only three:**

1. **U1 store schema** — agreed jointly before either track writes models.
2. **`price_repository` read signatures** — the chart agent runs on both markets, so the frame contract must satisfy `normalize_external_price_history` and the India LambdaMART feature builder equally.
3. **Combiner weight matrix** — lands once, in `combiner/horizon_policy.py`, after both agents exist.

Everything else is independent.

---

## 7. Configuration

```
STOCKSTART_PG_DSN=postgresql+psycopg://stockstart:***@localhost:5432/stockstart
ALPHAVANTAGE_API_KEY=...
ALPHAVANTAGE_DAILY_BUDGET=25
ALPHAVANTAGE_QA_SAMPLE_SIZE=20
INVESTMENT_RESEARCH_ENABLE_ALPHAVANTAGE=1
INVESTMENT_RESEARCH_ENABLE_YFINANCE=1
# FMP_API_KEY intentionally unset — disables the FMP fallback path everywhere
```

Leave the FMP code in place. `FMPStableClient.from_environment()` returns `None` without a key, and `live_runner.py` already handles that branch; unsetting the variable is the whole change, and it keeps the option open at zero cost.

---

## 8. Risks and open questions

1. **yfinance is a single point of failure with no fallback.** The Jan-2025 four-day outage is the precedent. Mitigations: pin the version, run structural checks daily, keep the FMP code dormant rather than deleted so a key can re-enable a fallback in minutes. Accept and monitor rather than pretend otherwise.
2. **Alpha Vantage's over-limit response is a JSON note, not an HTTP error.** A naive client stores the note as data. Explicit test required.
3. **Backfill volume.** ~6,000 symbols × 1,250 sessions ≈ 7.5M rows. Fine for Postgres; build indexes after the bulk load.
4. **Survivorship bias.** Fixed by LISTING_STATUS delisted — but only if delisted symbols are actually attempted and their emptiness recorded. Verify in U4 rather than assuming.
5. **Hourly coverage.** Full-universe hourly is large and mostly unused, and yfinance caps it at ~730 days. Restrict to a watchlist; the chart agent must degrade to daily-only cleanly.
6. **QA tolerances are guesses until measured.** Record the observed deviation distribution for a fortnight before fixing thresholds, or you'll drown in false `SUSPECT` flags.
7. **Screener freshness.** Nightly rebuild means intraday screens are stale. Acceptable for MVP; state it in the UI rather than letting users assume live data.
8. **Assumption to confirm:** this constraint covers market/company data. News and sentiment feeders (Exa, Reddit, Alpaca news) are untouched. Flag if that's wrong — it would change the sentiment agent's US coverage substantially.

---

## 9. Sources

- [Alpha Vantage API documentation](https://www.alphavantage.co/documentation/) — endpoint reference, `outputsize` semantics, `LISTING_STATUS`
- [Alpha Vantage premium plans](https://www.alphavantage.co/premium/) and [review of free limits (2026)](https://tradingtoolshub.com/review/alpha-vantage/) — 25 req/day, 5/min, `outputsize=full` premium-gated
- [Alpha Vantage delisted stocks (`LISTING_STATUS&state=delisted`)](https://www.macroption.com/alpha-vantage-delisted-stocks/) and [symbol listing](https://www.macroption.com/alpha-vantage-symbols/)
- [yfinance multi-ticker download internals](https://deepwiki.com/ranaroussi/yfinance/4.2-working-with-multiple-tickers) — batching, threading, index realignment, per-ticker error aggregation
- [yfinance guide](https://algotrading101.com/learn/yfinance-guide/) and [OHLC discrepancy issue #1610](https://github.com/ranaroussi/yfinance/issues/1610) — reliability caveats
- [Alpha Vantage vs Yahoo Finance comparison](https://dev.to/pickuma/alpha-vantage-vs-yahoo-finance-api-free-market-data-for-side-projects-an-honest-comparison-411o) — the Jan-2025 breakage precedent
- [TradingAgents (arXiv:2412.20138)](https://arxiv.org/abs/2412.20138) — technical analyst role in a multi-agent framework
- [QuantAgent (arXiv:2509.09995)](https://arxiv.org/html/2509.09995v3) — Indicator / Pattern / Trend / Risk decomposition
- In-repo: `MVP_Full_Architecture_Plan.md`, `India_Data_Ingestion_Layer_Implementation_Plan.md`, `orchestration/live_runner.py` (provider precedence), `data/fundamental/fetcher.py`, `data/fundamental/india_bhavcopy_stores.py` (`normalize_external_price_history`), `orchestration/nodes/ingestion_node.py`, `orchestration/combiner/schemas.py`, `paths.py`
