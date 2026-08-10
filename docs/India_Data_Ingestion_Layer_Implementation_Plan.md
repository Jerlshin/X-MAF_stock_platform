# India Data Ingestion Layer — Final Implementation Plan

**Date:** 2026-08-10
**Version:** v4.1 — implementation progress update to the v4 final baseline
**Storage:** local SQLite first; PostgreSQL-compatible repository boundary
**Scope:** Indian market ingestion, screener data, and integration with the current research pipeline
**Status:** In progress — approximately 35–40% of the complete plan is implemented; the local-store
and historical-price foundation is approximately 90% complete

This document is self-contained. It keeps the shared provider/repository layering from
`US_Track_And_Chart_Agent_Guide.md`, but this document is authoritative when the two plans disagree
about the India storage deployment.

---

## 1. Final decisions

1. **Use a local SQLite database now.** The default database is
   `runtime/cache/india_ingestion.sqlite`. Its path comes from `config/storage.py`, with environment
   overrides. No local PostgreSQL server is required for the MVP.

2. **Keep agents isolated from providers and database details.** The permanent layering rule is:

   ```text
   providers -> parsers -> repositories -> agent adapters -> agents / screener / API
   ```

   Agents never import IndianAPI, NSE downloaders, SQLAlchemy models, or raw SQLite connections.

3. **Run India ingestion as a pre-graph coordinator.** The current graph starts with
   `fundamental_node`, while the current `ingestion_node` only loads sentiment text. Therefore
   `run_live_pipeline()` must call `IndiaIngestionCoordinator.ensure_coverage()` before building
   graph state. Provider I/O must not be scattered through graph nodes.

4. **IndianAPI is the primary structured runtime provider, not the historical OHLC source.** Use it
   for live quotes, screeners, company snapshots, financial statements, valuation series, indices,
   news, announcements, corporate actions, transcripts, ratings, forecasts, and documents.

5. **NSE bhavcopy is the authoritative historical daily OHLC source.** Repair the existing downloader
   for UDiFF files, backfill at least five years, and then ingest each new official bhavcopy. Use
   yfinance `.NS` only for gaps and quality comparison.

6. **Never manufacture OHLC.** IndianAPI `/historical_data` returns dated Price, DMA, Volume, and
   valuation series. Those observations belong in `historical_series`, never in `price_bars`.

7. **Build the screener from cached local data.** The browser calls the platform API; the platform
   API queries SQLite. The browser never receives the IndianAPI key and never calls IndianAPI.

8. **Preserve current stores during the transition.** Existing fundamental, ownership, news, and
   screener-import contracts remain usable. India runs point them at the India store or consume
   repository adapters. This avoids a big-bang rewrite of trained features, replay tests, and reports.

9. **PostgreSQL is a later deployment change, not a new architecture.** New tables use portable
   SQLAlchemy types and repository interfaces. PostgreSQL cutover happens only after the remaining
   direct-`sqlite3` consumers have repository adapters.

---

## 2. Audited current state

| Area | Current code | Consequence for this plan |
|---|---|---|
| Environment | `environment.py` loads `.env`; `paths.py` owns `CACHE_ROOT` | Add settings modules; do not read `.env` inside providers |
| Fundamental cache | `SnapshotStore`, SQLite | Preserve `FundamentalSnapshot` output contract |
| Ownership cache | `OwnershipStore`, SQLite with PIT filing-date reads | Map IndianAPI ownership evidence into existing schemas |
| News cache | `NewsStore`, SQLite with article dedupe and `first_seen_at` | Reuse for IndianAPI company news; add provider provenance |
| Regime prices | `MarketDataService`, yfinance plus private Parquet caches | Replace India reads with `PriceRepository`/`IndexRepository`; keep yfinance fallback |
| Pipeline preparation | `live_runner.py` loads fundamentals, ownership, model features, and regime frames before the graph | India coordinator must run before these loaders |
| Graph order | `fundamental -> ingestion -> regime -> sentiment -> combiner -> report` | Do not expect `ingestion_node` to feed the earlier fundamental node |
| Text ingestion | `ingestion_node.py` uses `UnifiedDataFeeder` | Add stored IndianAPI news/transcript evidence as feeders |
| Replay | `run_manifest.py` captures scoring inputs | Extend manifest source/coverage metadata; replay makes zero provider calls |
| Chart/macro/risk agents | Directories are placeholders | Prepare repositories now; wire nodes only when those agents exist |
| India bhavcopy | Downloader has legacy URLs; parsers lack UDiFF columns; canonical output is absent | UDiFF repair is a hard gate for historical chart data |

The existing three-stock IndianAPI probe proved that `/stock`, `/historical_data`,
`/historical_stats`, and `/recent_announcements` return useful data. The saved RELIANCE six-month
response contains 122 dated observations but only Price, DMA50, DMA200, and Volume—no historical
Open, High, Low, or Close series.

---

## 3. Scope and non-goals

### 3.1 MVP scope

- NSE equity symbol master and aliases.
- Five years of official daily OHLCV history.
- Delayed live/current-session quotes for the screener.
- Company profiles, financial series, ratios, shareholding, and valuation history.
- Market indices and market-mover lists.
- Company news, announcements, corporate actions, ratings, documents, and transcripts.
- Analyst forecasts and target-price snapshots for selected/watchlist stocks.
- Local freshness, usage-budget, lineage, quality, and replay metadata.
- Read adapters for every current agent and report consumer.
- FastAPI screener endpoint and a cached screener snapshot.

### 3.2 Explicit non-goals

- Tick-level or execution-grade market data.
- WebSocket streaming; the documented IndianAPI product is delayed request/response data.
- Historical intraday candles beyond the documented one-day endpoint.
- Treating IndianAPI Price history as OHLC.
- Scraping Screener.in pages.
- Scoring IndianAPI vendor labels such as `overall_rating`, `riskMeter`, or
  `activeStockTrends`. They are stored only as vendor cross-checks.
- Scoring `/ai_news`; it is pre-summarized beta metadata without sufficiently independent evidence.
- Replacing the existing trained-data Parquet workflow. SQLite is the runtime system of record;
  Parquet remains the versioned training/backtest artifact format.

---

## 4. Target architecture

```text
IndianAPI       NSE UDiFF bhavcopy       yfinance gap-fill       RBI/FRED
    |                    |                       |                    |
    +--------------------+-----------+-----------+--------------------+
                                     |
                             provider adapters
                                     |
                          raw capture -> pure parsers
                                     |
                          IndiaIngestionCoordinator
                                     |
              +----------------------v-----------------------+
              | runtime/cache/india_ingestion.sqlite         |
              | symbols, bars, quotes, company, events, ops  |
              +----------------------+-----------------------+
                                     |
                              repositories/adapters
              +----------+-----------+----------+-----------+
              |          |                      |           |
        fundamentals  ownership            regime       text evidence
              |          |                      |           |
              +----------+------ current graph +-----------+
                                     |
                              combiner -> report
                                     |
                      FastAPI report + screener endpoints
```

The coordinator performs network I/O only for a live/current run. Agents and reports perform local
reads only. A cache-only or replay run cannot construct a provider client.

---

## 5. Local database and configuration

### 5.1 Settings modules

Add:

```text
src/investment_research/config/
├── storage.py       # DB URL/path, SQLite pragmas, raw-payload root
└── india_data.py    # IndianAPI base URL, endpoint cadence, budget, batch size
```

`environment.load_project_environment()` remains the only dotenv loader. Settings modules read
`os.environ` after that helper has run. Secrets stay in the environment; `config/*.py` contains only
safe defaults and validation.

Configuration precedence:

1. `STOCKSTART_DB_URL` — full SQLAlchemy URL; reserved for PostgreSQL or an explicit SQLite URL.
2. `INDIA_DATA_DB_PATH` — local SQLite path.
3. Default: `CACHE_ROOT / "india_ingestion.sqlite"`.

Recommended local configuration:

```dotenv
INDIAN_API_KEY=...
INDIAN_API_BASE_URL=https://dev.indianapi.in
INVESTMENT_RESEARCH_ENABLE_INDIANAPI=1

# Optional; this is already the config.py default.
INDIA_DATA_DB_PATH=runtime/cache/india_ingestion.sqlite

INDIAN_API_BATCH_SIZE=50
INDIAN_API_DAILY_REQUEST_BUDGET=0
INDIAN_API_SCREENER_REFRESH_SECONDS=120
INDIA_RAW_PAYLOAD_TTL_DAYS=180
```

`INDIAN_API_BATCH_SIZE=50` is a provisional configuration value, not a documented provider limit.
P0 must measure the accepted batch size before choosing the production default. A budget of `0`
means reconcile against `/usage`; it does not mean unlimited calls.

Future PostgreSQL configuration:

```dotenv
STOCKSTART_DB_URL=postgresql+psycopg://user:password@host:5432/stockstart
```

No agent or coordinator signature changes during that cutover.

### 5.2 SQLite operating rules

- Use SQLAlchemy 2.x for new ingestion tables and repositories.
- Enable `foreign_keys=ON`, WAL mode, `busy_timeout`, and `synchronous=NORMAL` on each SQLite
  connection.
- Create engines lazily inside each process. FastAPI report workers use `spawn`; database engines and
  connections must never cross a process boundary.
- Permit one ingestion writer at a time. Acquire an ingestion lease before scheduled or on-demand
  refreshes; report workers are readers.
- Use short transactions and 1,000–5,000-row bulk upserts for bars.
- Use the SQLite backup API for consistent backups; do not copy the live file directly.
- Keep large PDFs, audio, and extracted documents under a content-addressed directory such as
  `runtime/cache/india_raw/<sha256>/`; store their hash, metadata, and relative path in SQLite.

### 5.3 Portable schema rules

- Use generic `JSON` in models, with PostgreSQL `JSONB` as a dialect variant later.
- Do not place SQLite JSON functions or PostgreSQL JSON operators in agent code.
- Keep dialect-specific upsert construction inside repositories.
- Use UTC timestamps internally and retain source timezone/IST metadata.
- Use Alembic from the first new table; SQLite migrations run in batch mode.
- Add `sqlalchemy>=2.0` and `alembic>=1.13` to project dependencies now. Add `psycopg` only during
  PostgreSQL deployment.

### 5.4 Coexistence with current SQLite stores

The new DB is the canonical India ingestion store. During P1–P6:

- `SnapshotStore`, `OwnershipStore`, and `NewsStore` keep their public methods.
- India-specific constructors receive the configured India DB path where table names do not collide,
  or use thin repository adapters when a store cannot yet share the file.
- `screener_import.sqlite` remains separate because it is an operator-import audit store, not provider
  ingestion.
- US defaults remain unchanged.
- Direct `sqlite3` stores are moved behind protocols before PostgreSQL cutover. Until then,
  PostgreSQL is not considered enabled even if `STOCKSTART_DB_URL` is set.

---

## 6. Canonical data model

### 6.1 Core tables

| Table | Grain / key | Important fields |
|---|---|---|
| `symbols` | canonical symbol | NSE symbol, BSE code, ISIN, IndianAPI ID/name, aliases, sector, industry, active dates |
| `price_bars` | symbol · interval · timestamp | true OHLC, previous close, adjusted values, volume, turnover, delivery, quality, source |
| `live_quotes` | symbol · observed timestamp | open, high, low, provider close field, LTP, depth, change, source timestamp |
| `historical_series` | symbol · metric · date | Price, DMA50, DMA200, Volume, delivery %, PE, PTB, EV/EBITDA, MCS, frequency |
| `index_levels` | index · timestamp | price, change, exchange, source |
| `company_snapshots` | symbol · observed date | profile, key metrics, analyst view, vendor labels, raw reference |
| `financial_periods` | symbol · statement · period · available-at | normalized line items, currency, scale, reported period |
| `shareholding_patterns` | symbol · period · holder class · available-at | promoter, FII, DII, MF, public, pledge |
| `corporate_actions` | symbol · action · ex-date | dividend/split/bonus/rights details and provenance |
| `announcements` | stable content hash | category, published-at, title, URL, symbol |
| `credit_ratings` | symbol · agency · rating date | rating, outlook, instrument, available-at |
| `company_documents` | URL/content hash | document type, publication date, local path, extraction status |
| `transcripts` | symbol · call date · content hash | text/path, speakers when available, publication/first-seen timestamps |
| `analyst_snapshots` | symbol · measure · snapshot date | targets, recommendations, actual/estimate values, provider age |
| `market_movers` | list kind · observed timestamp · symbol | rank, price, change, volume, vendor trend labels |
| `screener_snapshots` | symbol · snapshot timestamp | denormalized filter columns plus freshness and data-quality flags |

`historical_series` is deliberately separate from `price_bars`. A dated Price observation is not a
bar and can never satisfy a chart agent's OHLC requirement.

### 6.2 Operations and lineage tables

| Table | Purpose |
|---|---|
| `raw_payloads` | endpoint, request hash, response hash/path, fetched-at, HTTP status, schema version |
| `fetch_watermarks` | last attempt, last success, last complete data timestamp, consecutive failures |
| `fetch_log` | duration, item counts, warnings, status, provider cost estimate |
| `provider_usage` | `/usage` snapshots and per-endpoint deltas |
| `ingestion_runs` | lease, run mode, requested symbols, start/end, final status |
| `quality_audits` | invariant failures, cross-provider differences, quarantine decisions |
| `schema_versions` | parser and normalized-record versions for reprocessing |

Every normalized row carries `source`, `source_record_id`, `fetched_at`, `available_at`,
`raw_payload_id`, `parser_version`, and `parse_warnings` either directly or through a common mixin.

### 6.3 Repository contracts

Agents depend on protocols such as:

```python
class PriceRepository(Protocol):
    def bars(self, symbols, interval, start, end, *, as_of): ...
    def latest_quotes(self, symbols, *, known_by): ...

class CompanyRepository(Protocol):
    def fundamental_snapshots(self, symbols, *, known_by): ...
    def company_evidence(self, symbol, *, known_by): ...

class EvidenceRepository(Protocol):
    def signals(self, symbol, start, end, *, known_by): ...

class ScreenerRepository(Protocol):
    def query(self, filters, sort, page, page_size, *, known_by=None): ...
```

Return Pydantic/dataclass records, not ORM instances or SQLite rows.

---

## 7. Source strategy and endpoint priorities

### 7.1 Source allocation

| Data | Primary | Secondary | Notes |
|---|---|---|---|
| Historical daily OHLCV | NSE bhavcopy UDiFF/legacy | yfinance `.NS` | IndianAPI history is not OHLC |
| Current-session quotes | IndianAPI batch live | single `/get_stock_data` | Delayed snapshots, stored in `live_quotes` |
| Daily provisional bar | Verified post-close batch payload | yfinance | Official bhavcopy overwrites overnight |
| Company/fundamentals | IndianAPI | yfinance, authorized Screener import | Cache `/stock`; it is a large response |
| Ownership | Official NSE connectors | IndianAPI, operator import | Preserve filing/availability dates |
| Indices | IndianAPI `/indices` | yfinance benchmark/VIX | Confirm India VIX coverage in P0 |
| Company evidence | announcements/documents/concalls | IndianAPI company news, Exa | Exchange/company evidence receives higher credibility |
| Macro | RBI/FRED plus IndianAPI indices/commodities | cached files | Do not substitute US rates for India |

### 7.2 Endpoint priority

**P0/P1 endpoints — implement first**

- `/ping`, `/usage`, `/static/all_stocks.json`
- `/nse_stock_batch_live_price`, `/get_stock_data`, `/1D_intraday_data`
- `/stock`, `/historical_stats`, `/statement`, `/historical_data`
- `/indices`
- `/company_news`, `/recent_announcements`, `/corporate_actions`
- `/concalls`, `/documents`, `/annual_reports`, `/credit_ratings`
- `/stock_forecasts`, `/stock_target_price`

**Screener/market overview endpoints**

- `/trending`, `/NSE_most_active`, `/price_shockers`, `/fetch_52_week_high_low_data`

**Deferred unless the product uses them**

- BSE batch path, mutual funds, IPO detail, and commodities beyond macro context.
- `/ai_news` remains metadata-only.

Do not make the endpoint count a design invariant. The provider catalog can add or remove operations;
capability tests and endpoint fixtures are authoritative.

### 7.3 Price correctness rules

1. Intraday live responses always enter `live_quotes` first.
2. The documented batch example implies that `close` may be the previous close while `ltp` is the
   current price. P0 must verify field semantics during and after market hours.
3. A provisional daily bar may be created only after the market-close cutoff and only after the test
   confirms how to obtain the final session close (commonly post-close `ltp`).
4. Official bhavcopy is the authoritative final daily bar and overwrites a lower-ranked provisional
   bar field-by-field.
5. `/1D_intraday_data` can be aggregated into candles for that one captured session, but it does not
   backfill six months of intraday history.
6. `/historical_data` Price/DMA/Volume values remain `historical_series` even if the Price value looks
   like a daily close.

### 7.4 Field-level source precedence

- Daily OHLC: official NSE UDiFF/legacy bhavcopy > verified IndianAPI post-close snapshot > yfinance.
- Volume/turnover/delivery: official bhavcopy > IndianAPI where present > yfinance.
- Fundamentals: filed/official data > IndianAPI structured data > yfinance > operator import.
- Ownership: official NSE filing > IndianAPI > operator import.
- Announcements and actions: exchange/company evidence > aggregator summaries.
- News: canonical publisher content > IndianAPI/Exa summaries. Summaries never replace source text.

A lower-ranked source may fill a null field but may not blank or overwrite a higher-ranked populated
field without a quality-audit record.

### 7.5 NSE legacy/UDiFF normalization

Route legacy bhavcopy files through the last officially parallel legacy date and UDiFF files from the
configured transition date onward. The UDiFF final-file pattern to support is:

```text
https://nsearchives.nseindia.com/content/cm/
BhavCopy_NSE_CM_0_0_0_{YYYYMMDD}_F_0000.csv.zip
```

The parser must accept both legacy and UDiFF aliases:

| Canonical | Legacy aliases | UDiFF alias |
|---|---|---|
| date | `TIMESTAMP`, `DATE1` | `TradDt` |
| symbol | `SYMBOL` | `TckrSymb` |
| series | `SERIES` | `SctySrs` |
| open | `OPEN`, `OPEN_PRICE` | `OpnPric` |
| high | `HIGH`, `HIGH_PRICE` | `HghPric` |
| low | `LOW`, `LOW_PRICE` | `LwPric` |
| close | `CLOSE`, `CLOSE_PRICE` | `ClsPric` |
| previous close | `PREVCLOSE`, `PREV_CLOSE` | `PrvsClsgPric` |
| volume | `TOTTRDQTY`, `TTL_TRD_QNTY` | `TtlTradgVol` |
| turnover | `TOTTRDVAL`, `TURNOVER_LACS` | `TtlTrfVal` |
| ISIN | `ISIN`, `ISIN_CODE` | `ISIN` |

Confirm the actual header of one downloaded transition-era file in P0/P2 and keep aliases
case-insensitive. Filter the equity series after normalization, not before, so legacy and UDiFF indices
stay aligned.

---

## 8. Provider and ingestion package layout

```text
src/investment_research/data/
├── store/
│   ├── engine.py                 # URL resolver, PID-safe engine, SQLite pragmas
│   ├── models/                   # portable SQLAlchemy models
│   ├── repositories/             # no provider logic
│   └── migrations/               # Alembic
├── providers/
│   ├── base.py                   # provider result/status contracts
│   └── india/
│       ├── indianapi_client.py   # auth, transport, retry, usage accounting
│       ├── indianapi_endpoints.py
│       ├── parsers/
│       ├── nse_downloader.py     # UDiFF-aware download adapter
│       ├── bhavcopy_parser.py
│       └── yfinance_india.py
├── ingestion/
│   ├── coverage.py               # requirement and freshness records
│   ├── india_coordinator.py
│   ├── scheduler.py
│   └── quality.py
└── adapters/
    ├── india_fundamental.py      # repository rows -> FundamentalSnapshot
    ├── india_ownership.py        # rows -> OwnershipRiskOverlay
    ├── india_regime.py           # rows -> RegimeMarketData frames
    └── india_evidence.py         # rows -> IngestedSignal
```

Reuse and gradually move the existing bhavcopy code rather than creating a second unrelated
downloader.

### 8.1 Client rules

- Key from `INDIAN_API_KEY`; default base URL from safe config is `https://dev.indianapi.in`.
- Kill switch: `INVESTMENT_RESEARCH_ENABLE_INDIANAPI`.
- Request flow: budget check -> request -> raw persist -> parse -> normalized transaction -> fetch log.
- Retry connection failures, 408, and 5xx with bounded jitter. Do not blindly retry 401, 403, 422, or
  429.
- Treat per-symbol missing data as a status, not an exception that aborts the universe.
- Capture quota/rate-limit headers and reconcile `/usage` at controlled run boundaries.
- Redact headers and secrets from logs, reports, request hashes, and fixtures.

### 8.2 Status contract

Use one vocabulary everywhere:

```text
provided | loaded | empty | stale | skipped | error
```

Each status includes `reason`, `source`, `last_complete_at`, `fetched_at`, `record_count`, and
`provider_calls`. Market-closed empty mover lists are `empty`, not `error`.

### 8.3 Coordinator contract

```python
ensure_coverage(
    symbols: list[str],
    as_of: datetime,
    horizon: str,
    requirements: set[str],
    refresh: bool,
) -> IndiaCoverageReport
```

Requirements are explicit capabilities such as `daily_bars`, `fundamentals`, `ownership`,
`company_evidence`, `regime_indices`, `screener_quotes`, and `transcripts`. A warm cache returns a
coverage report with zero provider calls.

---

## 9. Ingestion workflows and cadence

### 9.1 Bootstrap/backfill

1. Sync `/static/all_stocks.json` into `symbols`.
2. Repair legacy/UDiFF bhavcopy routing and column mappings.
3. Download and normalize at least five years of sessions.
4. Import bars in date batches with quality checks and idempotent upserts.
5. Fill isolated gaps with yfinance and mark those rows lower precedence.
6. Populate company/fundamental data in budgeted symbol batches.
7. Build the first screener snapshot.

### 9.2 Post-close daily job

1. After the configured market-close buffer, fetch batch live quotes in measured chunks.
2. Validate timestamps and create provisional bars only when P0 field-semantic checks pass.
3. Refresh indices and screener materialization.
4. Fetch the official UDiFF bhavcopy when available and overwrite provisional fields by precedence.
5. Run bar invariants, update watermarks, and mark the session complete.

### 9.3 Intraday screener job

- Refresh only the configured screener universe, not every research endpoint.
- One request per accepted symbol batch per refresh interval.
- Store snapshots and serve stale data with an explicit age when the budget or provider is unavailable.
- Refresh fundamentals separately; never call `/stock` on each screener refresh.
- Use `/usage` deltas to measure whether the provider bills batch requests per request or per symbol.

Daily request estimate:

```text
ceil(universe_size / measured_batch_size)
    * market_session_seconds / refresh_interval_seconds
```

### 9.4 On-demand report preflight

For an India report, `run_live_pipeline()` asks the coordinator only for missing/stale capabilities for
the selected symbols. It then builds agent inputs entirely from repositories. A report request must not
trigger full-universe refreshes.

### 9.5 Evidence and slower data

| Data | Default cadence |
|---|---|
| Live screener quotes | 1–5 minutes, budget-dependent |
| Final daily bars | post-close plus overnight official overwrite |
| Indices/movers | 5–15 minutes during market hours |
| Company snapshot | daily for watchlist; weekly for universe |
| Financial statements/shareholding | weekly check; refresh on announcement |
| News/announcements | 15–60 minutes for watchlist; daily for universe |
| Transcripts/documents/ratings | daily watchlist poll; weekly universe sweep |
| Forecasts/target prices | weekly or on-demand |
| Symbol master/IPO additions | daily |

---

## 10. Wiring to the current agents and pipeline

### 10.1 `live_runner.py` preflight

Change the India live path to:

```text
normalize tickers
-> IndiaIngestionCoordinator.ensure_coverage(...)
-> load FundamentalSnapshot / ownership / regime / evidence from repositories
-> construct current StockOrchestratorState
-> invoke current graph
-> attach IndiaCoverageReport to source_status and manifest
```

US behavior stays unchanged. Historical `as_of_date` and replay runs are read-only and make zero live
calls.

### 10.2 Fundamental agent

- `IndiaFundamentalAdapter` converts normalized financial/company records into the existing
  `FundamentalSnapshot` schema.
- `load_fundamental_snapshots()` selects the India adapter when `market == "INDIA"`; current yfinance,
  FMP, and authorized-import paths remain fallbacks.
- Peer-universe loading continues to return the existing snapshot type.
- Preserve `source_freshness`, field provenance, statement basis, currency/scale, and quality score.
- The LambdaMART live feature builder receives the same snapshot/ownership contracts, so model code
  does not import IndianAPI.

### 10.3 Sentiment agent

- Add stored-evidence feeders for IndianAPI company news and transcripts.
- Normalize news as `ContentType.NEWS_SHORT` and transcripts as
  `ContentType.CORPORATE_TRANSCRIPT`.
- Use IndianAPI ID/name aliases from `symbols` to resolve `.NS` tickers correctly.
- Preserve source publication time, `first_seen_at`, canonical URL, title/body, and provider name.
- If `/concalls` returns only a document link, the document extraction step must complete before a
  transcript signal becomes `is_substantive=True`.
- `UnifiedDataFeeder` dedupes IndianAPI evidence with Exa/yfinance evidence; the sentiment scoring
  engine remains unchanged.

### 10.4 Regime classifier

- `IndiaRegimeAdapter` returns the current `RegimeMarketData` DataFrames from stored index/bars data.
- Prefer IndianAPI/NSE NIFTY index data; retain yfinance `^NSEI` and `^INDIAVIX` fallbacks.
- Continue using RBI/DBIE data for rates. Do not substitute US rate series when India macro is absent.
- The regime node remains provider-agnostic.

### 10.5 Ownership overlay

- Map IndianAPI shareholding history and announcements to existing ownership records.
- Preserve official NSE as the higher-precedence source.
- `load_ownership_overlays()` reads the same `OwnershipRiskOverlay` contract as today.
- Insider disclosures from announcements are evidence only until their parser has a stable filing ID
  and filing timestamp.

### 10.6 Combiner and confidence

- The combiner does not query the DB.
- Extend `recommendation_evidence_context` with India coverage, freshness, and quality flags.
- Missing/stale critical inputs reduce confidence; they never silently receive a bullish or bearish
  default.
- Vendor ratings are excluded from component scores.

### 10.7 Reports, manifests, and API

- Extend `source_status` with provider calls, cache hits, last-complete timestamps, and quality flags.
- Add India coverage metadata to `RunManifestV2`; replay serializes scoring inputs, not DB handles.
- Update `news_digest` to read the injected India news repository/store.
- Reports cite canonical documents/articles and state when evidence is stale or unavailable.
- Keep current `/api/report`; add dedicated screener endpoints rather than running the full graph for a
  screener page.

### 10.8 Placeholder agents

The following are not implemented today and must not block the ingestion MVP:

- **Chart agent:** later reads only true `price_bars` with `has_ohlc=True` and quality `OK`/`UNVERIFIED`.
- **Macro agent:** later reads indices, commodities, and RBI series repositories.
- **Risk agent:** later reads ATR from bars, liquidity from quotes, ratings, and event flags.
- **Portfolio agent:** no India ingestion wiring in this phase.

The repository contracts and state fields can be prepared, but graph nodes are added only with the
corresponding agent implementation and tests.

---

## 11. Screener design

### 11.1 Data assembly

Build `screener_snapshots` from:

- latest `live_quotes`: LTP, session open/high/low, previous close, change, volume, depth;
- latest company snapshot: market cap, P/E, P/B, EPS, dividend yield, sector/industry;
- latest normalized fundamentals: growth, margin, leverage, ROE and quality fields;
- ownership: promoter/FII/DII/MF/pledge values;
- derived local indicators: distance to 52-week high/low, average volume, relative volume;
- provider mover endpoints: most-active/trending/shocker flags as contextual tags.

All denormalized fields carry their own source/freshness metadata or a snapshot-wide freshness summary.

### 11.2 API contract

Add:

```text
GET /api/screener
GET /api/screener/metadata
GET /api/screener/{symbol}
```

Support validated filters, allowlisted sort columns, pagination, market/session timestamp, and maximum
page size. Use bound parameters only. Return the last successful snapshot with `stale=true` when a live
refresh fails.

Example filters:

- price/change/volume/relative volume;
- market cap, P/E, P/B, ROE, debt/equity;
- sector and industry;
- distance from 52-week high/low;
- promoter pledge, FII/DII change;
- results/announcement/rating event flags.

### 11.3 Security and quota rules

- API key remains server-side.
- Frontend refreshes the platform endpoint, not IndianAPI.
- The scheduler owns provider refresh cadence; simultaneous browser sessions reuse one cached snapshot.
- Add rate limiting and a maximum filter/page payload to the platform API.

---

## 12. Point-in-time, provenance, and data quality

### 12.1 Point-in-time rules

- Every read accepts `known_by`/`as_of` and filters `available_at <= as_of`.
- Current provider data fetched today is never injected into a historical run.
- Financial periods use reported filing/publication dates when available. When absent, apply a
  documented conservative lag and retain `availability_is_estimated=True`.
- `period_end` is not an availability date.
- News/transcripts/documents store both `published_at` and `first_seen_at`.
- Analyst “age” snapshots may be used for current revision drift, but not treated as evidence we truly
  possessed on that historical date unless previously captured.
- Company snapshots are append-only by observation timestamp.

### 12.2 Bar invariants

- `high >= max(open, close)` and `low <= min(open, close)`.
- prices are positive and finite;
- volume/turnover are non-negative;
- one final row per symbol/interval/session;
- timestamps resolve to the expected NSE session date;
- suspected corporate-action discontinuities are flagged, not silently adjusted;
- no close-only series may pass the OHLC repository filter.

### 12.3 Quality and quarantine

- Parser errors attach to individual records and fetch logs.
- A failed invariant quarantines the row; it does not overwrite a valid higher-ranked row.
- Compare sampled bars and fundamentals across sources; threshold breaches create `quality_audits`.
- A year/session import must assert non-zero rows and minimum expected session coverage.
- Three consecutive endpoint failures trigger cooldown to protect the request budget.

---

## 13. Phased implementation plan

### 13.1 Implementation progress snapshot

**Progress date:** 2026-08-10

The percentages below are measured against each phase's complete exit criteria, not against whether a
demonstration or test path exists. In particular, the current screener is a historical-price test
screen backed by `price_bars`; it is not yet the live, fundamental, ownership, event, and
freshness-aware screener described in Section 11.

Verified implementation evidence:

- `runtime/cache/india_ingestion.sqlite` is migrated at revision `20260809_0001` and contains
  4,256,825 daily price bars for 3,469 symbols.
- Stored price coverage runs from 2016-08-09 through 2026-08-07, exceeding the five-year P2 minimum.
- The completed checkpoint is
  `runtime/checkpoints/india_data_2016-08-09_2026-08-07.json`; all download, parse, finalize,
  benchmark, membership, database-import, verification, and cleanup stages are complete.
- The canonical Parquet outputs contain 4,256,825 price rows, 4,932 NIFTY 50/NIFTY 500 benchmark
  rows, and a 500-symbol current-membership bootstrap.
- The historical test screener provides local SQL metadata, stock-list, search, sector, sort,
  pagination, per-symbol OHLC history, and candlestick/volume chart views.
- IndianAPI coverage probes successfully exercised `/stock`, `/historical_data`,
  `/historical_stats`, and `/recent_announcements` for two three-stock samples. These probes remain
  test utilities and have not been promoted into the production provider layer.
- `live_quotes`, `historical_series`, `raw_payloads`, `fetch_watermarks`, `fetch_log`,
  `provider_usage`, `ingestion_runs`, `quality_audits`, and `schema_versions` currently contain zero
  rows. This is the clearest boundary between the completed historical foundation and the remaining
  runtime/provider work.
- The India test suite passes (33 tests). The wider suite is 424 passed / 7 failed, and every failure
  is an optional-dependency or environment condition unrelated to India ingestion.

#### Independent audit findings (2026-08-10)

Every figure above was re-verified directly against `runtime/cache/india_ingestion.sqlite`, the
checkpoint file, and the source tree. All of them are accurate. The audit also found six conditions
that the phase percentages previously understated. They are folded into the tables below and are
recorded here because each one changes what "done" means for a phase.

1. **Official bhavcopy OHLC is being discarded by row-level dedup.** The UDiFF parser itself works:
   replaying `_read_old_zip` over a real `BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip` yields 1,909
   correctly labelled `nse_udiff_bhavcopy` rows. But `stage_finalize` in
   `build_india_price_store.py` assigns `sec_bhavdata` priority `0` and every other source priority
   `1`, then drops duplicates on `(symbol, date)` keeping first. Official bhavcopy rows therefore
   always lose, and no `nse_udiff_bhavcopy` or post-2019 `nse_legacy_bhavcopy` row survives into the
   store. This directly contradicts Section 7.4, which ranks official bhavcopy **above** derived
   products for OHLC. The dedup is row-level; the fix is the field-level precedence the schema was
   already designed for — `price_bars` already carries `ohlc_source_rank`, `volume_source_rank`, and
   `delivery_source_rank`, and every row currently has `ohlc_source_rank=100`, so the machinery
   exists but the bhavcopy importer never uses it. Take OHLC from official bhavcopy and delivery from
   `sec_bhavdata` instead of choosing one row wholesale.
2. ~~`prepare_india_bhavcopy_stores.py` was never updated for UDiFF.~~ **Withdrawn — this was an
   audit error.** The file carries all ten UDiFF aliases (`TCKRSYMB`, `OPNPRIC`, `HGHPRIC`, `LWPRIC`,
   `CLSPRIC`, `TRADDT`, `PRVSCLSGPRIC`, `TTLTRADGVOL`, `TTLTRFVAL`, `SCTYSRS`) in upper-case form,
   which is correct because `_column_lookup` upper-cases every header before matching. The original
   finding came from a case-sensitive search. No work is required here.
3. **Delivery data covers 73% of rows.** 3,090,555 of 4,256,825 rows have
   `delivery_quantity`/`delivery_percent` — exactly the `sec_bhavdata` subset. All 1,166,263
   `nse_legacy_bhavcopy` rows are null, so history before mid-2019 carries no delivery signal. This
   is the same root cause as finding 1: preferring whichever single row carries delivery is what
   forces the OHLC source choice. Field-level precedence resolves both at once.
4. **`price_bars` has no secondary index.** Only the primary-key index on
   `(symbol, interval, bar_at)` exists. Market-wide date scans — what the screener and every daily
   job perform — are unindexed across 4.26M rows in a 1.37 GB file. Operational indexes were
   scheduled for P7, but the screener already ships, so this moves into P2.
5. **`symbols` is thinner than the row count implies.** 3,469 rows, but only 500 carry sector and
   company name (the membership bootstrap) and **zero carry `indian_api_id`**. No symbol currently
   resolves to IndianAPI, which makes symbol sync a hard blocking prerequisite for P3, P4, and P5
   rather than a task inside P3.
6. **`pyarrow` is undeclared.** The pipeline reads and writes Parquet, but neither `pyproject.toml`
   nor `requirements.txt` lists `pyarrow` or `fastparquet`. Three `test_india_data_pipeline` tests
   fail on a clean install for this reason alone.

| Phase | Completion | Work completed | Work remaining to meet exit criteria |
|---|---:|---|---|
| **P0 — Capability lock** | **20%** | Built reusable live coverage probes; captured reports for RELIANCE/TCS/INFY and HDFCBANK/ITC/SBIN; verified four structured endpoints; confirmed that `/historical_data` Price/DMA/Volume observations are not historical OHLC candles | Measure the accepted batch-live symbol count and billing delta; resolve Developer-plan `/usage` access; verify `close` versus `ltp` during and after market hours; capture large/mid/small-cap sanitized fixtures; inspect concalls, documents, ratings, indices, forecasts, targets, movers, and symbol-ID mappings |
| **P1 — Local store foundation** | **90%** | Added `storage.py` and `india_data.py`; secret-safe settings; SQLAlchemy engine; PID-safe lazy connections; SQLite WAL/foreign-key/busy-timeout rules; portable JSON/UTC types; Alembic baseline; 12 foundation tables; symbol, price, and lease repositories; repository round-trip and precedence tests | Complete the remaining repository families as their P3–P5 models are added; finish explicit spawned-worker/concurrent-reader acceptance coverage. Backup/restore remains P7 work |
| **P2 — NSE price path** | **85%** | Added legacy and UDiFF routing/aliases in both bhavcopy modules (UDiFF parse verified against a real 2024-07-08 file: 1,909 rows); accepted NSE CSV/ZIP and mislabeled XLSX payloads; created resumable staged parsing; generated canonical Parquet stores; imported 4,256,825 rows into SQL; covered 2016-08-09 through 2026-08-07 including 516 post-transition sessions; added idempotent upserts and final count/date verification | **Replace row-level dedup with field-level source precedence so official bhavcopy supplies OHLC and `sec_bhavdata` supplies delivery (findings 1 and 3)**; **add operational indexes on `price_bars` (finding 4, moved from P7)**; declare `pyarrow` (finding 6); reconcile missing download dates against an official NSE session calendar; add isolated yfinance gap-fill with lower precedence; populate bar-quality audits/flags; replace the current-constituent membership bootstrap with real PIT membership |
| **P3 — IndianAPI provider** | **15%** | Added validated provider settings and test-only coverage/OHLC clients; recorded sample payload shapes and request counts | **Symbol sync first — no symbol currently carries `indian_api_id`, which blocks P3/P4/P5 (finding 5)**; then create the production `data/providers/india/` transport, endpoint catalog, retry policy, typed status contract, parsers, raw-payload persistence, hash dedupe, fetch watermarks/logs, budget enforcement, `/usage` reconciliation, sanitized fixtures, and failure-mode tests |
| **P4 — Quotes and screener** | **30%** | Added a read-only historical screener API/UI over SQLite; supports server-side search, sector filtering, allowlisted sorting, pagination, OHLC history, and candlestick/volume charts; the browser never receives the IndianAPI key or calls IndianAPI | Populate `live_quotes`; implement batch refresh, request reuse, post-close provisional bars and official overwrite; add `screener_snapshots` materialization/repository; ingest mover endpoints; expose snapshot age, per-field freshness and `stale=true`; add market-cap, valuation, fundamental, ownership, relative-volume, 52-week, and event filters; measure provider calls and add platform rate limiting |
| **P5 — Company/evidence paths** | **5%** | Coverage probes demonstrated that company profiles, financials, metrics, shareholding, corporate-action data, analyst fields, recent news, history, and announcements are available in sample responses | Add models, migrations, parsers, repositories and ingestion for company snapshots, statements, valuation series, ownership, actions, announcements, news, ratings, documents, transcripts, forecasts, and targets; preserve publication/first-seen/available-at timestamps; add document extraction and PIT queries; emit stored news/transcripts as `IngestedSignal` records |
| **P6 — Current pipeline wiring** | **10%** | Existing `run_live_pipeline()` can normalize India tickers and run the legacy yfinance/FMP/ownership/regime paths; replay remains isolated from live execution | Implement `IndiaIngestionCoordinator.ensure_coverage()` before all graph input loaders; add fundamental, ownership, regime, and evidence adapters over the new repositories; make agents consume the India store rather than provider/legacy paths; attach coverage/freshness/quality to confidence and reports; upgrade `RunManifestV1` to the planned India-aware manifest v2; prove an end-to-end fixture run and a zero-call warm-cache run |
| **P7 — API, scheduling, and operations** | **30%** | Added FastAPI historical screener routes, UI navigation, a chart view, database-backed pagination, the historical ingestion CLI/pipeline, checkpointing, local restart persistence, and focused API/UI tests | Add intraday and post-close scheduler commands; ingestion status/budget APIs and CLI reports; stale-snapshot acceptance tests; shared-refresh/concurrent-client tests; SQLite backup/restore; raw-payload retention; operational indexes and latency targets; live acceptance suite; rate limiting; monitoring/cooldown; operational runbook |

**Overall implementation estimate: 35–40%.** The historical-data and local-store slice is usable for
testing, charting, and price research. The remaining majority is the production IndianAPI runtime,
the richer live screener, company/evidence ingestion, current-agent integration, and operational
automation.

**Immediate work order after the audit.** Symbol sync leads P3, because nothing downstream can
resolve an IndianAPI identifier until it exists.

#### Audit remediation — implemented 2026-08-10

| Item | Status | Change |
|---|---|---|
| Finding 6 — `pyarrow` undeclared | **Done** | Added `pyarrow>=15.0` to `pyproject.toml` dependencies |
| Findings 1 and 3 — row-level dedup discards official OHLC | **Done (code)** | `build_india_price_store.py` now applies field-level precedence: `OHLC_SOURCE_RANK` / `DELIVERY_SOURCE_RANK` tables, `_merge_field_group`, and a per-group merge replacing the `sec_bhavdata`-always-wins `drop_duplicates`. A higher-ranked source that is null for a group no longer blanks a populated lower-ranked value. Covered by `tests/test_india_bhavcopy_source_precedence.py` (6 tests) |
| Finding 4 — no operational index | **Done** | Alembic revision `20260810_0002` adds `ix_price_bars_interval_bar_at` and `ix_price_bars_source_bar_at`; matching `__table_args__` added to the `PriceBar` model. Applied to the live database: a single-session market-wide query now plans as `SEARCH … USING INDEX ix_price_bars_interval_bar_at` (2,416 rows in ~200 ms; a three-month market range in ~1 s) |
| Finding 2 | **Withdrawn** | Audit error; no work required |
| Finding 5 — `symbols` carries no `indian_api_id` | **In progress** | P3 symbol path started; see below |

#### P3 progress — started 2026-08-10

| Component | Status | Detail |
|---|---|---|
| `data/providers/base.py` | **Done** | The single status vocabulary (`provided`/`loaded`/`empty`/`stale`/`skipped`/`error`) as `ItemStatus` and `ProviderResult`, with `as_dict()` emitting the shape `ingestion_node` already stores. Typed exceptions for the four conditions that abort a whole call: disabled, budget exhausted, rate limited, authentication |
| `providers/india/indianapi_client.py` | **Done** | Transport with plan-aware base URL, kill switch, `RequestBudget` checked *before* the request and charged after, content-addressed raw-payload persistence, key-independent `request_hash`, header redaction, bounded-jitter retry on connection/408/5xx, and no retry on 401/403/422/429. `usage()` reconciles local accounting against the provider's own counters |
| `providers/india/parsers/symbols.py` | **Done** | `/industry_search` mapping (verified against the OpenAPI document) plus defensive readers for the unconfirmed `/static/all_stocks.json` shapes. Alias derivation is restricted to provider-supplied names, and a single-word residue is rejected as too broad for news matching. `merge_symbol_records` applies field-dependent precedence: exchange-filed ISIN is never overwritten, provider-described attributes refresh each sync, aliases union |
| Tests | **Done** | `tests/test_indianapi_client.py` (20) covers 200/null/empty/401/403/422/429/5xx/timeout/non-JSON/budget/redaction; `tests/test_india_symbol_parsers.py` (19) covers payload shapes, skip-not-guess behaviour, and merge precedence. Suite: **469 passed** |
| `store/repositories/operations.py` | **Done** | `OperationsRepository` over `fetch_watermarks`, `fetch_log` and `provider_usage`, with `WatermarkState.is_fresh()` (7-day symbol-master policy) and `in_cooldown()` (3 consecutive failures rest a resource for 6 hours) |
| `ingestion/symbol_sync.py` | **Done** | `SymbolSyncCoordinator` tries `/static/all_stocks.json` once, falls back to an `/industry_search` sweep, enriches through `merge_symbol_records`, upserts via `SymbolRepository`, and returns a `SymbolSyncReport` with coverage percent and named unresolved symbols. A fresh watermark short-circuits with zero provider calls; budget exhaustion and rate limits are reported, not raised |
| `ingestion/india_provider_cli.py` | **Done** | `investment-research-india-provider` with `status`, `ping`, `usage`, `symbols` (`--dry-run`, `--force`, `--search-term`). `status` and `--dry-run` need no key |
| Tests | **Done** | `tests/test_india_symbol_sync.py` (12) covers enrichment, ISIN preservation, coverage counting, `/industry_search` fallback, watermark/log writes, warm-cache zero-call behaviour, cooldown, budget exhaustion, dry run. Suite: **481 passed** |

Verified against the live store: `status` reports 3,469 known symbols, 0 with a provider id, coverage
0.0%. That is the P3 baseline to move.

`/static/all_stocks.json` still has no confirmed live shape, which is why the reader accepts several
encodings and warns rather than failing. Confirming it is a P0 item that remains open.

Test suite after remediation: **430 passed**, 7 pre-existing failures unrelated to India ingestion
(missing `xgboost`, and Exa/FMP environment-dependent assertions).

**Outstanding host step.** The precedence fix changes code, not stored data. The canonical Parquet
and the 4.26M imported rows still carry the old row-level provenance until `stage_finalize` is
re-run and re-imported. The shards needed for this survived cleanup and already contain
**1,117,051 `nse_udiff_bhavcopy` rows** — exactly the count currently mislabelled `sec_bhavdata` —
so no re-download is required. Re-running was attempted but the concat of 11.7M shard rows exceeds
the 3 GB development sandbox; run it on a host with more memory:

```bash
PYTHONPATH=src python -m investment_research.data.fundamental.build_india_price_store finalize
PYTHONPATH=src investment-research-india-data --stage database_import
```

Expected after the re-run: post-2024-07-08 rows report `source='nse_udiff_bhavcopy'`, pre-2019 rows
keep official legacy OHLC, and delivery coverage rises above the current 73% because delivery is now
merged in rather than winning or losing with its whole row. If memory is still tight, the durable fix
is to chunk `stage_finalize` by symbol range rather than concatenating every shard at once.

### 13.2 Approved phase scope and exit criteria

| Phase | Work | Exit criteria |
|---|---|---|
| **P0 — Capability lock** | Extend the live probe on `dev.indianapi.in`; capture sanitized fixtures for large/mid/small caps; measure batch maximum and `/usage` delta; verify `close` vs `ltp`; inspect concalls/documents/ratings response shapes and symbol-ID mapping | Findings recorded; no unknown field semantics in P1 endpoints |
| **P1 — Local store foundation** | Add `config/storage.py`, `config/india_data.py`, SQLAlchemy engine, SQLite pragmas, portable models, repositories, Alembic baseline, ingestion lease | Store round-trips locally; warm worker processes open their own connections; migrations are repeatable |
| **P2 — NSE price path** | Add legacy/UDiFF URL routing, UDiFF column aliases, one canonical output path via `paths.py`, per-year assertions, resumable five-year backfill, DB importer | At least five years of true OHLCV, including post-June-2024 sessions; rerun changes zero final rows |
| **P3 — IndianAPI provider** | Transport, raw capture, budget/usage tracking, parsers, symbol master, endpoint fixtures, typed statuses | Unit tests cover 200/null/empty/401/422/429/5xx/timeout and parser coercions |
| **P4 — Quotes and screener** | Batch quote refresh, post-close provisional logic, official overwrite, screener materializer/repository, mover endpoints | Cached screener works with provider disabled; field freshness visible; request count measured |
| **P5 — Company/evidence paths** | Company/fundamental/valuation, ownership, actions, news, announcements, ratings, documents, transcripts, forecasts | Records are PIT-queryable; transcript/news adapters emit valid `IngestedSignal` records |
| **P6 — Current pipeline wiring** | India preflight in `live_runner`, fundamental/ownership/regime/evidence adapters, source status, manifest v2, report digest integration | End-to-end India fixture run feeds fundamental, sentiment, regime, ownership, combiner, and report; warm-cache run makes zero calls |
| **P7 — API, scheduling, and operations** | Screener FastAPI routes/UI, CLI, scheduler commands, status/budget report, backup/retention, live acceptance suite | Local restart preserves data; concurrent readers work; scheduler is idempotent; operational runbook complete |

Dependency order:

```text
P0 -> P1 -> P3 -> P4/P5 -> P6 -> P7
       |
       +-> P2 -----------------> P6 chart/regime price readiness
```

Start P2 downloads as soon as its parser test passes because it has the longest wall-clock time.

### 13.3 Required code touchpoints

- `src/investment_research/environment.py` — keep loader; no secret logging.
- `src/investment_research/paths.py` — add canonical India DB/raw roots.
- `src/investment_research/config/` — storage/provider settings.
- `src/investment_research/data/fundamental/download_india_nse_data.py` — UDiFF routing.
- `build_india_price_store.py` and `prepare_india_bhavcopy_stores.py` — UDiFF mappings and one path.
- `src/investment_research/orchestration/live_runner.py` — India preflight and repository loaders.
- `src/investment_research/xmaf/connectors/aggregator.py` — stored India evidence feeder factory.
- `src/investment_research/orchestration/run_manifest.py` — coverage/source metadata v2.
- `src/investment_research/api.py` — screener routes.
- `pyproject.toml` — dependencies and India ingestion CLI.

---

## 14. Verification matrix

### 14.1 Unit tests

- Endpoint parser fixtures for every implemented family.
- Numeric coercion for commas, percentages, string numerics, missing/null values, and IST timestamps.
- Price-only history is rejected by `PriceRepository`.
- UDiFF and legacy bhavcopy files normalize to the same record contract.
- Source precedence updates only eligible fields.
- Symbol aliases resolve `RELIANCE`, `RELIANCE.NS`, BSE code, ISIN, and IndianAPI ID consistently.

### 14.2 Store tests

- SQLite schema/migration from empty DB.
- Bulk-upsert idempotency.
- PIT reads and first-seen/publication boundaries.
- Writer lease and concurrent read behavior.
- Raw-payload hash dedupe and reparse without a new API call.
- Backup/restore smoke test.

### 14.3 Pipeline tests

- India fixture run reaches fundamental, ownership, regime, sentiment, combiner, and report.
- Transcript modality is non-empty when a substantive transcript fixture exists.
- Cache-only and replay modes fail if any network method is invoked.
- Warm-cache live run uses zero provider calls.
- Missing/stale data reduces confidence and appears in diagnostics.
- Manifest replay produces the same scoring digest.

### 14.4 Screener tests

- Filter/sort/pagination correctness.
- No SQL interpolation from user filters.
- Multiple UI clients reuse one provider refresh.
- Stale snapshot remains readable and labeled after provider failure.
- Batch-size and request-count metrics appear in status output.

### 14.5 Live acceptance tests

Live calls remain explicit and env-gated. A bounded acceptance run should:

1. read `/usage`;
2. fetch one three-symbol batch;
3. fetch selected company/evidence endpoints for one symbol;
4. read `/usage` again;
5. write sanitized fixtures and a quota delta report;
6. assert the key never appears in output.

---

## 15. Risks and unresolved measurements

1. **Batch limit and billing are undocumented.** Measure accepted symbol count and `/usage` deltas before
   setting screener cadence.
2. **`close` field semantics require proof.** The documented example suggests previous close. Do not
   create final bars until live and post-close fixtures confirm the rule.
3. **Transcript payload may be links rather than text.** P5 size depends on whether PDF/audio extraction
   is required.
4. **NSE download stability.** Use resumable downloads, polite concurrency, validation, and official
   UDiFF formats.
5. **SQLite writer contention.** One writer, WAL, short transactions, and cached UI reads are mandatory.
   Sustained multi-user write demand is the PostgreSQL migration trigger.
6. **Availability dates may be absent.** Estimated lags must be explicit and conservative; do not claim
   exact historical availability.
7. **Provider data drift.** Version parsers, retain raw payload hashes, and quarantine unknown schemas.
8. **Existing direct SQLite consumers.** PostgreSQL cannot be enabled until these are behind repository
   protocols; track this as a cutover checklist, not an assumption.

---

## 16. PostgreSQL migration trigger and procedure

Migrate when one or more become true:

- hosted multi-user deployment;
- concurrent ingestion writers are required;
- SQLite lock waits breach the service SLO;
- the screener/query workload no longer meets latency targets after indexing;
- operational requirements need managed backups, replicas, or high availability.

Cutover procedure:

1. Complete repository adapters for all direct-`sqlite3` consumers.
2. Add the PostgreSQL driver and validate the same Alembic model set on a temporary server.
3. Pause the SQLite writer and take a consistent backup.
4. Export canonical records through repositories, not ad-hoc table copies.
5. Import into PostgreSQL and compare counts, hashes, PIT queries, screener results, and replay digests.
6. Run read-only shadow comparisons.
7. Change `STOCKSTART_DB_URL`, enable the PostgreSQL writer, and retain SQLite as a rollback artifact.

Agents, coordinator signatures, and API contracts do not change.

---

## 17. Definition of done

The India ingestion layer is complete when:

- five years of official OHLCV are locally queryable, including current UDiFF sessions;
- IndianAPI current quotes and P1 company/evidence endpoints are normalized with measured request
  costs;
- the screener serves cached, filterable India data without exposing the provider key;
- the current fundamental, sentiment, regime, ownership, combiner, report, API, manifest, and replay
  paths consume repository outputs successfully;
- price-only history cannot enter the OHLC table;
- historical runs make no current-data calls and pass PIT tests;
- a warm-cache report makes zero provider calls;
- all data rows expose source, freshness, and lineage;
- the local DB can be recreated from migrations/backfill and restored from backup;
- PostgreSQL migration is possible through the repository boundary after the explicit cutover gate.

---

## 18. Primary references

- [IndianAPI Developer documentation and current endpoint schemas](https://dev.indianapi.in/)
- [NSE All Reports — CM UDiFF Common Bhavcopy](https://www.nseindia.com/all-reports)
- [NSE Forms and Formats — UDiFF specifications](https://www.nseindia.com/static/resources/forms-formats-members)
- [NSE UDiFF guidance](https://nsearchives.nseindia.com/web/sites/default/files/inline-files/UDiFF%20guidance%20document_Ver1.0.pdf)
- In-repo: `MVP_Full_Architecture_Plan.md`, `US_Track_And_Chart_Agent_Guide.md`,
  `Exa_News_And_Quant_Data_Plan.md`, `paths.py`, `environment.py`, `live_runner.py`,
  `orchestration/graph.py`, `orchestration/nodes/ingestion_node.py`, `run_manifest.py`,
  `data/fundamental/store.py`, `data/news/store.py`, `data/ownership/store.py`, and the India
  bhavcopy scripts.
