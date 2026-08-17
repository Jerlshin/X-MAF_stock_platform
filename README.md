# StockStartAI Investment Research System

StockStartAI is a cache-first, point-in-time-aware investment research pipeline for India and the
United States. It combines peer-relative fundamental analysis, market-regime classification,
recent-news sentiment, ownership evidence, deterministic score reconciliation, replayable run
manifests, and typed Markdown/PDF/API reports in one Python package.

This README is the current codebase handbook as of **2026-08-13**. The detailed phase history is in
[the long-term implementation plan](docs/implementation_plan_long_term_report.md), while the
[release policy](docs/long_term_report_release_policy.md) is authoritative for launch status,
limitations, and marketing constraints.

> **Important:** the output is research-only, non-personalised information. The relative research
> score is not fair value, forecast probability, or an instruction to buy, hold, or sell a security.

## Contents

- [Current status](#current-status)
- [Available features](#available-features)
- [System architecture](#system-architecture)
- [Agents and graph-node functions](#agents-and-graph-node-functions)
- [Long-term report](#long-term-report)
- [Markets, universes, and horizons](#markets-universes-and-horizons)
- [Quick start](#quick-start)
- [CLI and library usage](#cli-and-library-usage)
- [Web UI and API](#web-ui-and-api)
- [India data operations](#india-data-operations)
- [Ownership, news, and authorised imports](#ownership-news-and-authorised-imports)
- [Models, training, and promotion safety](#models-training-and-promotion-safety)
- [Storage and data contracts](#storage-and-data-contracts)
- [Configuration](#configuration)
- [Codebase map](#codebase-map)
- [Testing and validation](#testing-and-validation)
- [Documentation and utility scripts](#documentation-and-utility-scripts)
- [Known limitations](#known-limitations)
- [Development rules](#development-rules)

## Current status

### India long-term pipeline

The technical implementation and validation work in Phases 0–8 is complete. Current-date India
reports support the Nifty 500 universe:

| Coverage measure | Current result |
|---|---:|
| Supported names | 500 |
| Canonical sector classified | 500/500 |
| Eligible fresh fundamental snapshots | 462/500 (92.4%) |
| Robust sector peer groups | 417 |
| Thin sector peer groups | 42 |
| Broad-market fallback | 3 |
| Insufficient comparative evidence | 38 |

The fresh 462-snapshot population has been backfilled and stored. The subsequent annual/interim
period-semantics revalidation also completed. It found a material public-band change rate, so the
manual Phase 3 promotion-review trigger remains active.

Technical acceptance passed the representative Phase 8 set, zero-provider-call cache runs, PDF
content/layout gates, manifest replay, backup/restore, and the initial two-concurrent-report service
contract. The latest full regression result recorded by the implementation plan is **709 passed,
3 skipped, and 31 subtests passed**.

### Release state

| State | Status |
|---|---|
| Closed/internal technical use | Available |
| Relative research scorecard | Technically complete |
| Full ten-section long-term report | Technically complete behind `--enable-phase8-analysis` |
| Public marketing/launch | **Not yet authorised** |

Public launch still requires:

1. model/product-owner sign-off on the Phase 3 post-backfill promotion review; and
2. final data-licensing/source-display-rights, disclosure, product, and compliance approval.

Do not treat technical completion as marketing approval. See
[the release policy](docs/long_term_report_release_policy.md) for the exact permitted claims.

### United States track

The US data path, deterministic fundamental score, regime inputs, sentiment connectors, ownership
support, reports, and training tools are present. The saved US LambdaMART v2 artifact is deliberately
**quarantined** by [the model-safety policy](config/model_safety.json) because its historical
point-in-time metadata and survivorship lineage have not passed the current promotion standard.
US reports therefore fail closed on unsafe learned-model output and retain deterministic fallbacks.

## Available features

| Area | Available behavior |
|---|---|
| Fundamental research | Annual/interim statement normalisation, TTM overlay, quality/growth/safety/valuation/investment factors, peer-relative ranks, missing-data suppression, source provenance |
| Peer universe | Nifty 500 scheduled materialisation, canonical India sector taxonomy, robust/thin/market-fallback/insufficient states, deterministic tie-aware midranks |
| Learned ranking | Optional two-model LambdaMART ensemble, strict feature contract, artifact freshness and lineage safety gates, deterministic fallback |
| Market regime | Equity trend, volatility, rates, macro growth, and overall risk classification with market-native inputs and explicit `UNKNOWN` fallbacks |
| News and sentiment | Yahoo, EXA, Reddit, Alpaca, FMP, and stored India evidence adapters; entity filtering; Tier 0 triage, optional FinBERT Tier 1, optional local-LLM Tier 2, contradiction-aware fusion |
| Ownership/governance | Point-in-time promoter/shareholding, pledge, NSE deal/insider, SEC Form 4 and mapped 13F evidence; bounded overlay and visible availability |
| Score combiner | Bounded fundamental/news/regime/ownership contributions, exact attribution ledger, evidence sufficiency, signal agreement, long-term label hysteresis |
| Research scorecard | Price and benchmark facts, sourced company profile/revenue mix, annual trend tables, recent developments, relative score and evidence reconciliation |
| Capital returns | Display-only NOPAT, invested capital, ROIC history/stability, WACC range, ROIC spread, reinvestment, sustainable growth, capital allocation |
| Valuation | Display-only reverse DCF, bear/base/bull values, 3x3 sensitivity grid, implied growth, uncertainty-aware range, independent valuation verdict |
| Long-term analysis | Quantitative moat proxy, governance evidence, measurable thesis drivers, bull/base/bear scenarios, falsifiers, ten-section evidence ledger |
| Outputs | Retail and analyst typed views, Markdown, PDF, JSON, API payloads, source statuses, diagnostics, run metrics, immutable manifests |
| Reproducibility | Historical/as-of gates, zero-live-call manifest replay, canonical scoring digests, versioned scoring/presentation policies |
| Operations | Official NSE history pipeline, provider refresh scheduler, peer refresh, status/budget APIs, backup/restore, retention and price-quality repair |
| Screener | Read-only India screener APIs and browser UI with filters, sorting, point-in-time history, OHLC and volume views |

## System architecture

The public entry points all converge on `run_live_pipeline()`. It assembles cache/provider inputs,
builds one shared state object, invokes the six-node graph, then constructs the typed report view,
manifest, Markdown, PDF, source status, and run metrics.

```mermaid
flowchart LR
    CLI["CLI"] --> Runner["run_live_pipeline"]
    API["FastAPI worker"] --> Runner
    Library["Python library"] --> Runner

    Cache["PIT caches and canonical India store"] --> Runner
    Providers["Optional live providers"] --> Runner
    Manifest["Replay manifest"] --> Runner

    subgraph Graph["Sequential research graph"]
        F["1. Fundamental"] --> I["2. Evidence ingestion"]
        I --> R["3. Market regime"]
        R --> S["4. X-MAF sentiment"]
        S --> C["5. Combiner"]
        C --> V["6. Report trace"]
    end

    Runner --> F
    V --> View["Typed retail/analyst view"]
    View --> MD["Markdown"]
    View --> PDF["PDF"]
    View --> JSON["API/JSON"]
    Runner --> OutManifest["Versioned run manifest"]
    Runner --> Metrics["Stage/call/cache/evidence metrics"]
```

The graph uses LangGraph when it is installed, which is an optional extra.
`pipeline/graph.py` declares the node sequence once and builds either backend from it, so the local
sequential fallback runs the same nodes in the same order; `tests/test_graph_backend_equivalence.py`
asserts that by execution.

### Execution contracts

- **Cache-first by default.** CLI, API, and library calls do not refresh providers unless explicitly
  requested. Scheduled jobs own expensive universe refresh and enrichment work.
- **Point-in-time safe.** Historical runs only consume evidence whose availability/filing date is on
  or before the decision date. A historical `--as-of-date` forcibly disables current live refresh.
- **Fail closed.** Missing or invalid evidence remains unavailable; it does not become zero. Unsafe
  model artifacts, unstable FCF, financial-sector industrial DCF/ROIC, and insufficient peer groups
  are withheld with a reason.
- **Per-ticker isolation.** A missing article, snapshot, price series, or report section does not
  abort otherwise valid tickers.
- **Presentation/scoring separation.** Phase 6–8 analysis is display-only. Enabling it cannot modify
  the canonical combined score, published internal label, or scoring digest.
- **Replayable.** A saved manifest captures scoring inputs, component hashes, policy versions, and
  published-label state. Replay verifies the expected digest and performs zero live calls.
- **One typed view.** Retail, analyst, API, PDF, and future presentation layers consume the same
  report view models. Audience changes detail, not the score.

## Agents and graph-node functions

“Agent” in this repository means a bounded analytical subsystem with a typed input/output contract.
Only the components listed as active below run in the unified graph.

| Order | Agent/node | Main function | Responsibility | Primary output |
|---:|---|---|---|---|
| 1 | Fundamental agent | `analysis.fundamental.runner.run_fundamental_agent()` | Build factors for the full requested+peer universe, score deterministic dimensions, optionally merge safe LambdaMART output, and generate traceable drivers/cautions | `FundamentalAgentOutput[]` |
| 2 | Ingestion node | `pipeline.nodes.ingestion_node.ingestion_node()` | Load one normalised evidence stream per ticker, preserve caller-provided streams, record feeder status, and retry an empty 7-day search once with a bounded window up to 30 days | `text_corpus_stream`, `ingestion_status` |
| 3 | Regime agent | `pipeline.nodes.regime_node.regime_node()` | Classify equity trend, volatility, rates, macro growth, overall regime, confidence, and drivers | `RegimeNodeOutput` |
| 4 | Sentiment agent | `pipeline.nodes.sentiment_node.sentiment_node()` | Map the market regime into sentiment fusion weights, run the sentiment cascade for entity-relevant evidence, and produce a bounded factor | `SentimentAlphaFactor` by ticker |
| 5 | Combiner agent | `pipeline.nodes.combiner_node.combiner_node()` | Filter ineligible fundamentals, combine bounded signals, assess evidence, apply long-term label stability, preserve exact attribution, and optionally explain through Ollama | combined recommendation by ticker |
| 6 | Report node | `pipeline.nodes.report_node.report_node()` | Render the graph-level Markdown research trace; the runner then builds shared typed views and final PDF/Markdown artifacts | `report_markdown` and report artifacts |

The node wrappers in `pipeline/nodes/` isolate failures per ticker and carry state forward. The
analysis they wrap lives in `analysis/` and `scoring/`; a node contains no analytical logic.

### Fundamental agent

The active production entry point is
`src/investment_research/analysis/fundamental/runner.py`. Its stages are:

1. `feature_builder.py` derives validated factor rows from `FundamentalSnapshot` records, using the
   shared formulas in `contracts/factor_definitions.py`.
2. `score_engine.py` forms comparison groups, calculates tie-aware peer ranks, suppresses invalid
   dimensions, and reweights the remaining dimensions to exactly 1.00, against the policy in
   `analysis/fundamental/dimensions.py`.
3. `model_scorer.py` optionally scores a schema-compatible frame with an allowed LambdaMART bundle.
4. `explanation_engine.py` converts ranks and provenance into structured drivers, cautions, flags,
   peer descriptions, and attribution.
5. `analysis/narration/fundamental.py` may add a non-scoring explanation; deterministic output
   remains available.

The deterministic dimension weights are:

| Dimension | Base weight |
|---|---:|
| Quality | 0.25 |
| Growth | 0.20 |
| Safety | 0.20 |
| Valuation | 0.15 |
| Investment | 0.20 |

Revenue acceleration is currently display-only because the point-in-time validation panel contains
only 37 labelled observations. Thin/fallback peer groups suppress valuation ranks, and fewer than
10 usable market references produce no comparative score.

### Sentiment pipeline

The unified graph uses the evidence feeds under `data/acquisition/feeds/` and the sentiment cascade
under `analysis/sentiment/`:

1. `data/acquisition/feeds/aggregator.py` normalises source records into `IngestedSignal` objects.
2. Tier 0 performs deterministic relevance/salience triage.
3. Tier 1 uses FinBERT when the optional ML dependencies/model are locally available.
4. Tier 2 may use a configured local LLM for difficult cases.
5. Fusion applies credibility, conviction, regime weights, duplicate control, and contradiction
   handling.
6. The narrative layer creates grounded explanation anchors.

Heavy sentiment dependencies are optional. If an offline model is missing, the pipeline records the
fallback and keeps sentiment neutral/bounded; it does not download a model during a cache-only run.

There is no TFT/GNN engine. Earlier revisions of this handbook implied one existed; the files that
suggested it were empty placeholders and were removed with the rest of the absorbed project's tree.
`analysis/chart/`, `analysis/macro/`, `analysis/risk/`, and `analysis/portfolio/` are the reserved
slots for that future work.

`research/backtesting/` (`weight_engine.py`, `post_trade_audit.py`) is real, tested code that the
unified graph does not call; it is designated for the future backtest harness.

### Ownership as a supporting subsystem

Ownership is not a separate graph node. `run_live_pipeline()` loads a point-in-time ownership
overlay before graph execution, and the combiner/report consume it. Filing date is distinct from
the ownership quarter date, and every decision-date lookup applies `filing_date <= decision_date`.
Promoter pledge can reduce score/evidence; promoter-holding direction and deal direction are shown
as evidence but are deliberately unscored.

### Optional explanation providers

- Fundamental explanations can use OpenAI-compatible, Anthropic, or Ollama providers through
  `analysis/narration/fundamental.py`.
- The combiner can use a local Ollama-compatible endpoint through
  `analysis/narration/combiner_client.py`.
- Provider explanations are narrative-only. A timeout or provider failure returns the deterministic
  explanation and a diagnostic.

### Reserved agent packages

The following packages are placeholders and are **not active scoring nodes**:

| Package | Current state |
|---|---|
| `analysis/chart/` | Reserved for a future chart/technical agent. The screener can display stored OHLC charts, but no chart agent contributes to the research score. |
| `analysis/macro/` | Reserved. Current macro/regime logic lives under `analysis/regime/`. |
| `analysis/risk/` | Reserved for a future standalone risk agent. |
| `analysis/portfolio/` | Reserved for future portfolio construction/suitability work. |

The architecture proposals in `docs/MVP_Full_Architecture_Plan.md` and
`docs/US_Track_And_Chart_Agent_Guide.md` describe future work, not current runtime features.

## Long-term report

### Base research scorecard

The default view (`retail-view-v3`) contains the relative research score, neutral score band,
evidence status, peer comparisons, price facts, company profile, annual financial trends, relevant
recent developments, source status, and disclosures. It intentionally does not claim to estimate
fair value.

### Feature flags

| Flag | View version | Adds | Score effect |
|---|---|---|---|
| none | `retail-view-v3` | Base relative scorecard | None beyond the versioned core score |
| `--enable-capital-returns` | `retail-view-v4` | ROIC, WACC range, spread, reinvestment, sustainable growth, capital allocation | None; display-only |
| `--enable-valuation` | `retail-view-v5` | Capital returns plus reverse DCF, scenarios, sensitivity and separate valuation verdict | None; display-only |
| `--enable-phase8-analysis` | `retail-view-v6` | Capital returns, valuation, moat proxy, governance, thesis/scenarios/falsifiers, ten-section evidence ledger | None; display-only |

`--enable-valuation` automatically computes the capital-return inputs it needs.
`--enable-phase8-analysis` automatically enables both capital returns and valuation in the report
view, so the other two flags are not required with it.

### Ten-section Phase 8 structure

1. Relative research score, separate valuation verdict, and one-line thesis.
2. Business profile, revenue mix, price facts, and benchmark performance.
3. Industry position and quantitative moat proxy.
4. Returns on capital and reinvestment.
5. Financial health and numeric annual trends.
6. Valuation, scenarios, reverse-DCF expectations, and sensitivities.
7. Thesis-breaking risks and filed governance evidence.
8. Entity-relevant recent developments.
9. Score, evidence, and attribution reconciliation.
10. Sources, availability ledger, methodology, and disclosures.

Every analytical section has its own availability/evidence state. Thin news cannot make a well-
sourced financial section look unavailable, and missing facts remain explicitly unavailable.

### Retail and analyst audiences

- `--report-audience retail` produces the concise report.
- `--report-audience analyst` adds the detailed evidence, confidence, provenance, reference, and
  diagnostics appendix.

The two audiences must have identical scores and internal labels. User-facing wording uses neutral
score bands rather than internal compatibility labels such as BUY/HOLD/AVOID.

## Markets, universes, and horizons

| Dimension | India | United States |
|---|---|---|
| Current launch universe | Current Nifty 500 | Configured/default ticker set; no public launch universe declared here |
| Fundamental cache | Canonical India store projected to the fundamental cache | Fundamental snapshot cache/provider ladder |
| Benchmark/regime | Nifty 50, India VIX, optional RBI/DBIE rate/macro | S&P 500/SPY, VIX, FRED |
| Learned-model state | Conditional, max-age and lineage gated | Quarantined |
| Ownership | NSE shareholding, promoter pledge, bulk/block and insider filings | SEC Form 4 and mapped 13F support |

The CLI accepts `long_term`, `short_term`, and `intraday`. The same six-node graph applies horizon-
specific combiner/regime policy, but the complete scorecard/capital-return/valuation/thesis work is
designed and validated for `long_term`. There is not yet a production chart agent, risk agent, or
portfolio agent providing feature parity for dedicated short-term/intraday products.

## Quick start

Python 3.10 or newer is required. From the repository root:

```bash
python3 -m venv ../venv
../venv/bin/python -m pip install --upgrade pip
../venv/bin/python -m pip install -e ".[api,dev]"
```

Optional integrations can be installed together:

```bash
../venv/bin/python -m pip install -e ".[api,dev,sentiment-providers,sentiment-ml,screener-xlsx]"
```

Base dependencies include pandas, NumPy, Pydantic, yfinance, XGBoost, LangGraph, ReportLab,
Matplotlib, SQLAlchemy, Alembic, and PyArrow. `pyproject.toml` is the dependency and console-script
source of truth.

### Run a cache-first India report

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research \
  --market INDIA \
  --tickers TCS.NS RELIANCE.NS CESC.NS \
  --horizon long_term \
  --enable-phase8-analysis
```

### Run a cache-first US scorecard

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research \
  --market US \
  --tickers AAPL MSFT GOOGL \
  --horizon long_term
```

Reports default to `runtime/reports/orchestrator/`; manifests default to `runtime/manifests/`.
When PDF dependencies are unavailable, the pipeline retains a Markdown fallback.

## CLI and library usage

### Core CLI controls

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research --help
```

Important arguments:

| Argument | Purpose |
|---|---|
| `--tickers` | Space- or comma-separated ticker selection |
| `--market` | `US` or `INDIA` normalisation context |
| `--horizon` | `long_term`, `short_term`, or `intraday` |
| `--as-of-date YYYY-MM-DD` | Historical decision boundary; disables current live refresh |
| `--refresh-data` | Explicitly allow a current-date live refresh |
| `--cache-only` | Deprecated explicit spelling of the default behavior |
| `--no-cache-fallback` | Fail missing data instead of reading a stale-but-labelled cache |
| `--model-feature-panel` | Supply a prepared LambdaMART feature parquet |
| `--no-live-model-features` | Use the prepared panel rather than building current features |
| `--sentiment-lookback-days 1-30` | Set the initial evidence lookback |
| `--llm-explanations` | Enable optional combiner/Ollama narrative |
| `--replay-manifest` | Reproduce an immutable run with zero live calls |
| `--no-label-stability` | Publish the raw internal label without long-term hysteresis |
| `--report-audience` | `retail` or `analyst` |
| `--enable-capital-returns` | Enable the Phase 6 display contract |
| `--enable-valuation` | Enable the Phase 7 display contract and its capital inputs |
| `--enable-phase8-analysis` | Enable the full Phase 8 ten-section display contract |
| `--json` | Print a compact machine-readable run summary |

Live refresh is an explicit, potentially provider-billed operation:

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research \
  --market INDIA --tickers TCS.NS --refresh-data
```

### Manifest replay

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research \
  --replay-manifest runtime/manifests/RUN.manifest.json \
  --enable-phase8-analysis
```

Replay reads the manifest’s precomputed fundamentals, regime, sentiment, ownership context,
component hashes, evidence digests, and label-policy state. It verifies the expected canonical
scoring digest and must make zero provider calls.

### Python API

```python
from investment_research.pipeline.runner import run_live_pipeline

result = run_live_pipeline(
    ["TCS.NS", "RELIANCE.NS"],
    market="INDIA",
    horizon="long_term",
    refresh_data=False,
    report_audience="analyst",
    enable_phase8_analysis=True,
)

print(result.report_pdf_path)
print(result.manifest_path)
print(result.final_state["run_metrics"])
```

Use only `investment_research.*` imports. The root can be overridden with
`INVESTMENT_RESEARCH_ROOT`; otherwise paths are resolved from the installed source file, not the
shell working directory.

## Web UI and API

Install the API extra, then start the local application:

```bash
../venv/bin/python -m pip install -e ".[api]"
../venv/bin/python main.py
```

Open `http://127.0.0.1:8000`; interactive OpenAPI documentation is at
`http://127.0.0.1:8000/docs`.

The browser UI supports:

- US/India market and ticker selection, including index/sector selection and up to 25 report names;
- long-term, short-term, and intraday horizon selection;
- simple retail or detailed analyst output;
- refresh, macro, and local-Ollama controls;
- report overview, company details, source/diagnostic trace, and PDF download;
- an India screener with filters/sorts and stored OHLC/volume history for 1m, 3m, 6m, 1y, 3y,
  and maximum periods.

The current browser form does **not** expose the Phase 6–8 report flags. Use the CLI or POST
`/api/report` to request the full long-term report.

### API endpoints

| Method | Route | Purpose |
|---|---|---|
| GET | `/` | Browser application |
| GET | `/api/tickers` | Available tickers by market |
| GET | `/api/india/screener/meta` | Legacy India screener metadata |
| GET | `/api/india/screener` | Legacy India screener query |
| GET | `/api/india/stocks/{symbol}/history` | Stored OHLC/volume history |
| GET | `/api/screener/metadata` | Rich screener filter metadata |
| GET | `/api/screener` | Read-only materialised screener query with rate limiting |
| GET | `/api/screener/{symbol}` | One materialised screener record |
| GET | `/api/india/ingestion/status` | Local ingestion state |
| GET | `/api/india/ingestion/budget` | Provider request-budget status |
| POST | `/api/report` | Run a report for at most 25 tickers |
| GET | `/api/report/{run_id}/download` | Download the completed PDF or Markdown artifact |

Example full-report request:

```bash
curl -X POST http://127.0.0.1:8000/api/report \
  -H 'Content-Type: application/json' \
  -d '{
    "market": "INDIA",
    "tickers": ["TCS.NS", "RELIANCE.NS", "CESC.NS"],
    "horizon": "long_term",
    "refresh_data": false,
    "report_audience": "analyst",
    "enable_phase8_analysis": true
  }'
```

API reports run in spawned worker processes to contain native XGBoost/OpenMP failures. The default
worker timeout is 900 seconds. Numerical libraries default to one native thread on macOS; both are
configurable through environment variables documented below.

## India data operations

The canonical India data layer is SQLAlchemy/Alembic backed and defaults to
`runtime/cache/india_ingestion.sqlite`. On-demand reports read it cache-first; scheduled/operator
commands perform refresh and maintenance.

### Official NSE historical bootstrap

The checkpointed pipeline downloads, parses, verifies, and imports official daily data:

```bash
../venv/bin/investment-research-india-data \
  --lookback-years 10 \
  --workers 4
```

Stages are `database`, `download`, `parse`, `finalize`, `benchmark`, `membership`,
`database_import`, `final_verification`, and `cleanup`. Useful controls include:

```bash
# Inspect the calculated checkpoint without running work.
../venv/bin/investment-research-india-data --status

# Resume from a chosen stage or stop after one for inspection.
../venv/bin/investment-research-india-data \
  --restart-stage database_import

../venv/bin/investment-research-india-data \
  --stop-after final_verification
```

The pipeline applies database migrations, validates fingerprints/counts/coverage, supports bounded
retries, and refuses broad cleanup roots. See the
[India operations runbook](docs/India_Data_Ingestion_Operations_Runbook.md) before a production
bootstrap, restore, or retention run.

### Scheduled operations

```bash
# Local health/run status; no refresh.
../venv/bin/investment-research-india-ops status

# Official/current refresh paths.
../venv/bin/investment-research-india-ops intraday --symbol TCS
../venv/bin/investment-research-india-ops post-close
../venv/bin/investment-research-india-ops regime-refresh

# Build the current Nifty 500 peer cache. Provider calls require explicit acknowledgement.
../venv/bin/investment-research-india-ops peer-refresh \
  --as-of-date 2026-08-13 --execute-live

# Database operations.
../venv/bin/investment-research-india-ops backup
../venv/bin/investment-research-india-ops retention --dry-run
../venv/bin/investment-research-india-ops repair-price-quality --dry-run
```

`restore` requires an explicit source and supports a guarded `--force`; follow the runbook rather
than treating it as a routine report command.

### IndianAPI provider control

```bash
# Local coverage only; no provider calls.
../venv/bin/investment-research-india-provider status

# Explicit provider operations.
../venv/bin/investment-research-india-provider ping
../venv/bin/investment-research-india-provider usage
../venv/bin/investment-research-india-provider symbols
../venv/bin/investment-research-india-provider \
  acceptance --execute-live --batch-symbol TCS --batch-symbol RELIANCE
```

Provider calls are budgeted and logged. Raw payload lineage, watermarks, leases, fetch logs, quality
audits, and circuit-open diagnostics are stored separately from normalised domain records.

## Ownership, news, and authorised imports

### Ownership ingestion

The default ownership database is `runtime/cache/ownership_live.sqlite`.

```bash
# India filed evidence.
../venv/bin/investment-research-ownership \
  nse-shareholding --ticker RELIANCE
../venv/bin/investment-research-ownership \
  nse-deals --ticker RELIANCE
../venv/bin/investment-research-ownership \
  nse-insider --ticker RELIANCE --since 2026-04-27 --until 2026-07-26

# US Form 4 evidence; SEC_USER_AGENT must identify the application/contact.
../venv/bin/investment-research-ownership \
  sec-form4 --ticker AAPL --cik 320193 --since 2026-01-01

# Read-only PIT coverage.
../venv/bin/investment-research-ownership \
  status --as-of 2026-08-13 --tickers RELIANCE.NS,TCS.NS
```

The bounded `locate` command can use EXA to find an official filing, but search snippets are never
parsed directly into ownership fields or model factors. A dedicated official-document parser must
normalise any located document.

### News/EXA operations

The news cache defaults to `runtime/cache/news_live.sqlite`. EXA uses a bounded deterministic query
plan, exact-timestamp and entity gates, duplicate/coverage checkpoints, and a default UTC-day budget
of USD 1.00.

```bash
../venv/bin/investment-research-news \
  aliases build --operator-csv config/company_aliases.csv

../venv/bin/investment-research-news \
  fetch AARTIPHARM.NS RELIANCE.NS --lookback-days 30

../venv/bin/investment-research-news status
../venv/bin/investment-research-news costs
```

`config/news_domain_policy.json` controls official/high/low-credibility and blocked domains. News
and web search are narrative/evidence sources; they are not generic quantitative-factor parsers.

For one-stock diagnostics without changing the production cache:

```bash
../venv/bin/python scripts/inspect_exa_news_pipeline.py SUZLON.NS --fetch-only
../venv/bin/python scripts/inspect_exa_news_pipeline.py SUZLON.NS --json
```

### Authorised Screener import

The system does not scrape Screener pages. Operators may import licensed/authorised CSV or XLSX
exports into `runtime/cache/screener_import.sqlite`:

```bash
../venv/bin/investment-research-screener-import \
  import /path/to/fundamentals.csv --kind fundamentals

../venv/bin/investment-research-screener-import \
  import /path/to/shareholding.csv --kind shareholding

../venv/bin/investment-research-screener-import status
```

Imported values fill missing runtime fields only, retain the actual import availability date, and
do not enter training panels. Material disagreements with populated primary-provider values are
reported rather than silently overwritten.

## Models, training, and promotion safety

### Runtime safety

`config/model_safety.json` is independent of the feature-column contract. It currently:

- quarantines US artifacts until point-in-time market-cap, membership, sector, and survivorship
  defects are rebuilt and revalidated; and
- permits India artifacts conditionally, with a 120-day panel/runtime freshness ceiling and
  required price/membership/sector lineage.

Audit a panel before training or promotion:

```bash
../venv/bin/investment-research-audit-panel \
  --market INDIA \
  --panel data/datasets/india/lambdamart/v3_bhavcopy/training_inputs/lambdamart_raw_IN_prepared.parquet \
  --decision-date 2026-08-13
```

Use `--json` for machine-readable CI output. A blocking finding returns a non-zero status. Changing
the artifact or its policy requires audit, historical/live feature parity, walk-forward validation,
and explicit promotion evidence; a successful training process does not auto-promote a model.

### Training/evaluation modules

| File | Role |
|---|---|
| `research/models/validate_lambdamart_dataset.py` | Panel/schema/lineage validation |
| `research/models/eda_lambdamart_dataset.py` | Dataset diagnostics and coverage analysis |
| `research/models/train_lambdamart.py` | Base training workflow |
| `research/models/train_lambdamart_walk_forward.py` | Point-in-time walk-forward evaluation |
| `research/models/train_lambdamart_final.py` | Final artifact bundle construction |
| `research/models/test_lambdamart_final_model.py` | Saved-bundle evaluation |
| `research/models/compare_lambdamart_final_models.py` | Candidate/baseline comparison |
| `research/panels/prepare_phase_panel.py` | Phase 4–6 candidate feature panels (`investment-research-prepare-phase-panel`) |
| `research/panels/ownership_promotion.py` | Ownership-feature promotion evidence (`investment-research-ownership-promotion`) |
| `research/panels/parity_harness.py` | Historical/live feature parity |

Everything in this table is offline. Nothing outside `research/` imports it, and
`tests/test_import_closure.py` proves by execution that no runtime entry point loads it. The
inference half runtime genuinely needs — model load, feature validation, prediction, the
cross-sectional transform, the ensemble blend, price features, and promotion-evidence verification —
lives in `analysis/fundamental/`, and the training modules import it back rather than keeping
copies.

The Phase 4–6 candidate workflow supports shared technical/fundamental families and PIT ownership
features without modifying currently promoted artifacts. Use each module’s `--help` for its dataset-
specific options, and retain feature whitelists plus validation/promotion reports beside artifacts.

### Live model features

India live features use stored/cached adjusted prices for requested names and a deterministic set of
same-sector peers, then call the same rolling calculations as the training builder. They provide 52
of 54 trained features; NSE deliverable quantity/percentage remain unavailable through yfinance.
Learned output is withheld when feature coverage is below 75%, peers are insufficient, price data
is missing or older than 10 calendar days, or the artifact-safety gate fails.

## Storage and data contracts

### Filesystem layout

Paths are defined centrally in `src/investment_research/platform/paths.py`:

```text
investment_research_system/
├── src/investment_research/       Python source
├── config/                        Versioned non-secret policies and templates
├── data/datasets/                 Large user-managed datasets (ignored by Git)
│   ├── us/
│   ├── india/
│   ├── sentiment/
│   ├── alternative/
│   └── shared/
├── artifacts/
│   ├── models/{us,india}/         Versioned model bundles
│   ├── backtests/                 Model/backtest evidence
│   └── reports/                   Persistent artifact reports
├── runtime/
│   ├── cache/                     Mutable databases and provider caches
│   ├── checkpoints/               Resumable ingestion state
│   ├── manifests/                 Immutable run snapshots
│   ├── reports/                   Generated report artifacts
│   ├── logs/                      Operational logs
│   └── decision_history.sqlite    Label-stability history
├── operator-inputs/               Operator-supplied source CSVs (provenance in its README)
├── scripts/                       Operator and release validators
├── tests/                         Unit, integration, replay, report, and release tests
├── ui/                            Browser assets
├── main.py                        Local FastAPI/UVicorn entry point
└── pyproject.toml                 Package/dependency/console-script definition
```

Large datasets, provider payloads, licensed exports, credentials, and generated runtime databases
must not be committed. See [dataset locations](data/datasets/README.md) and
[artifact locations](artifacts/README.md).

### Runtime databases

| Default path | Purpose |
|---|---|
| `runtime/cache/india_ingestion.sqlite` | Canonical India symbols, prices, financials, evidence, screener, regime data, provenance, and operations |
| `runtime/cache/fundamental_agent_live.sqlite` | Fundamental snapshots and scheduled peer materialisation |
| `runtime/cache/ownership_live.sqlite` | PIT ownership/deal/insider records |
| `runtime/cache/news_live.sqlite` | Normalised news records, coverage checkpoints, and EXA cost accounting |
| `runtime/cache/screener_import.sqlite` | Authorised operator-provided fundamentals/shareholding fallback |
| `runtime/cache/tier2_verdicts.sqlite` | Cached optional Tier 2 sentiment verdicts |
| `runtime/decision_history.sqlite` | Versioned long-term label observations and hysteresis state |

### Canonical India relational model

The SQLAlchemy schema is split into:

- **Core market records:** `Symbol`, `PriceBar`, `LiveQuote`, and `HistoricalSeriesPoint`.
- **Domain records:** `IndexLevel`, `IndexBar`, `MacroObservation`, `CompanySnapshot`,
  `FinancialPeriod`, `ShareholdingPattern`, `CorporateAction`, `Announcement`, `CreditRating`,
  `CompanyDocument`, `Transcript`, `AnalystSnapshot`, `MarketMover`, and `ScreenerSnapshot`.
- **Operations/lineage:** `RawPayload`, `FetchWatermark`, `FetchLog`, `ProviderUsage`,
  `IngestionRun`, `IngestionLease`, `QualityAudit`, and `SchemaVersion`.

Provenance mixins and repositories preserve source, raw-payload lineage, period/effective dates,
availability dates, quality state, and deterministic uniqueness keys. Annual and interim financial
periods are stored separately.

### Orchestrator state and manifests

`StockOrchestratorState` in `pipeline/state.py` is the shared graph contract. It carries raw
snapshots/frames/evidence, precomputed replay inputs, agent outputs, component hashes, evidence
digests, ownership overlays, diagnostics, errors, run metrics, report flags, and artifact paths.

Current policy versions are:

| Contract | Version |
|---|---|
| Manifest/scoring-input schema | `2.0` (legacy `1.0` remains readable) |
| Fundamental relative rank | `fundamental-rank-v3` |
| Combined score | `combiner-v3` |
| Evidence assessment | `confidence-v2` |
| Label stability | `label-stability-v1` |
| Capital returns | `capital-returns-v1` |
| India sector WACC ranges | `india-sector-wacc-range-v1-2026` |
| Valuation | `valuation-v1` |
| Long-term narrative | `long-term-analysis-v1` |
| Base/capital/valuation/Phase 8 report views | `retail-view-v3/v4/v5/v6` |

A scoring, confidence, or label-policy semantic change requires the relevant version bump and new
promotion/replay evidence. A serialized view change requires a report-view version bump.

## Configuration

Executable entry points call `load_project_environment()`, which reads the repository `.env` or the
file named by `INVESTMENT_RESEARCH_ENV_FILE` without overriding variables already exported by the
process. Keep secrets out of source, logs, manifests, and diagnostics. `.env.example` is the local
template; never commit the populated `.env`.

### Core/storage settings

| Variable | Meaning/default behavior |
|---|---|
| `INVESTMENT_RESEARCH_ROOT` | Override the resolved worktree root |
| `INVESTMENT_RESEARCH_ENV_FILE` | Load a dotenv file from another deployment path |
| `STOCKSTART_DB_URL` | Full SQLAlchemy database URL; absolute path required for SQLite |
| `INDIA_DATA_DB_PATH` | SQLite path when `STOCKSTART_DB_URL` is unset |
| `INDIA_RAW_PAYLOAD_ROOT` | Raw provider-payload storage root |
| `INDIA_SQLITE_BUSY_TIMEOUT_MS` | SQLite busy timeout; default 5000 ms |

### Provider/data settings

| Variable group | Purpose |
|---|---|
| `INVESTMENT_RESEARCH_ENABLE_INDIANAPI`, `INDIAN_API_KEY`, `INDIAN_API_BASE_URL` | IndianAPI enablement, credentials, and HTTPS endpoint |
| `INDIAN_API_BATCH_SIZE`, `INDIAN_API_DAILY_REQUEST_BUDGET`, `INDIAN_API_TIMEOUT_SECONDS` | Provider batching, budget, and timeout |
| `INDIA_RAW_PAYLOAD_TTL_DAYS`, `INDIA_POST_CLOSE_BUFFER_MINUTES` | Payload retention and post-close guard |
| `INDIA_RBI_MACRO_URL`, `INVESTMENT_RESEARCH_INDIA_MACRO_PATH` | RBI/DBIE macro source or operator CSV |
| `FMP_API_KEY` or `FINANCIAL_MODELING_PREP_API_KEY` | Financial Modeling Prep fallback |
| `EXA_API_KEY`, `INVESTMENT_RESEARCH_ENABLE_EXA`, `EXA_DAILY_BUDGET_USD` | EXA key, enable/disable, and daily budget |
| `EXA_NEWS_INCLUDE_DOMAINS`, `EXA_NEWS_EXCLUDE_DOMAINS`, `EXA_NEWS_QUERY_MODE` | News source/query policy overrides |
| `ALPACA_API_KEY_ID`, `ALPACA_API_SECRET_KEY` | Optional Alpaca news provider |
| `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, related Reddit credentials | Optional Reddit provider |
| `SEC_USER_AGENT` | Descriptive SEC application/contact header; not an API key |

### Model/runtime settings

| Variable | Purpose |
|---|---|
| `INVESTMENT_RESEARCH_NATIVE_THREADS` | OpenMP/numerical thread cap; defaults to 1 |
| `INVESTMENT_RESEARCH_REPORT_TIMEOUT_SECONDS` | Spawned API report timeout; defaults to 900 seconds |
| `LLM_PROVIDER`, `LLM_MODEL` | Optional fundamental explanation provider/model |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | Optional hosted explanation credentials |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `COMBINER_OLLAMA_MODEL` | Local explanation endpoint/model |
| `SENTIMENT_LLM_URL`, `SENTIMENT_LLM_MODEL` | Optional sentiment Tier 2 endpoint/model |
| `FINBERT_MODEL_ID`, `SPACY_MODEL` | Optional local sentiment model identifiers |

Advanced sentiment thresholds and timeouts are versioned/defaulted in
`analysis/sentiment/config.py`; change them only with targeted sentiment and combiner validation.

## Codebase map

### Top-level files and directories

| Path | Responsibility |
|---|---|
| `README.md` | Current codebase handbook |
| `main.py` | Loads the project environment and starts FastAPI/UVicorn on localhost |
| `pyproject.toml` | Package metadata, dependencies, pytest settings, and installed commands |
| `alembic.ini` | Canonical India schema migration configuration |
| `config/` | Model safety, news-domain policy, company aliases, and operator import templates |
| `data/datasets/` | Canonical large dataset locations |
| `artifacts/` | Versioned model/backtest/report bundles |
| `runtime/` | Mutable caches, logs, checkpoints, manifests, reports, backups |
| `docs/` | Implementation plans, audits, release policy, runbook, and future guides |
| `scripts/` | Diagnostics, data export, phase validators, release/concurrency validators |
| `tests/` | Test suite and deterministic release fixtures |
| `ui/` | `index.html`, `styles.css`, `app.js`, and `screener.js` |

### Python package

```text
src/investment_research/            nine layers; each may import only downward
├── __main__.py                     python -m entry point
├── api.py                          stable alias for the FastAPI app (uvicorn investment_research.api:app)
├── platform/                       paths, dotenv, native thread caps, time, serialization, settings
├── contracts/                      every cross-boundary type, factor formulas, market vocabulary,
│                                   metric display names, and all 17 version constants   [no I/O]
├── data/
│   ├── store/                      SQLAlchemy models, repositories, records, Alembic migrations
│   ├── reference/                  bundled vocabulary: universes, sectors, benchmarks, catalogs
│   │                               [no I/O — enforced]
│   ├── acquisition/                provider transports: india/, us/, feeds/, web_search/
│   ├── projection/india/           canonical India rows → the market-neutral runtime contracts
│   ├── ingestion/                  India pipeline, scheduler, coordinator, bhavcopy,
│   │                               ownership_refresh, peer_refresh
│   ├── snapshots/                  fundamental snapshot store, fetcher, interim overlay, PIT history
│   ├── evidence/                   news store, budget ledger, query planner, domain policy, aliases
│   ├── ownership/                  PIT ownership store plus India/US connectors
│   └── imports/                    authorised operator CSV/XLSX import store
├── analysis/                       fundamental/, regime/, sentiment/, ownership/, narration/,
│                                   capital_returns, valuation, long_term, model_integrity;
│                                   reserved: chart/ macro/ risk/ portfolio/
├── scoring/                        combiner engine, rules, confidence, label policy, labels
│                                   [contracts + platform only — enforced]
├── reporting/                      retail view, terminology, health bands, quality, news digest,
│                                   render/{markdown,pdf_primitives,pdf_layout}   [no I/O — enforced]
├── pipeline/                       state, graph, nodes/, metrics, manifest, replay, runner,
│                                   assembly/{config,inputs,model_features,ownership,evidence,
│                                   artifacts,diagnostics}
├── interfaces/                     cli/ (10 entry points) and http/{app,schemas,worker,deps,routers}
└── research/                       offline only: models/, panels/, datasets/, evaluation/,
                                    diagnostics/, backtesting/ — nothing below imports it
```

`docs/ARCHITECTURE.md` is the living description of these boundaries and the rules between them, and
`tests/test_architecture_boundaries.py` enforces them by parsing every module.

### Report modules

| File | Responsibility |
|---|---|
| `contracts/reporting.py` | Shared serialized retail/analyst/API/PDF contracts |
| `reporting/retail_view.py` | Converts graph state into the typed report view |
| `pipeline/assembly/evidence.py` | Price/profile/trend/development evidence loading (reporting performs no I/O) |
| `reporting/health_bands.py` | Presentation-only absolute-health context |
| `analysis/capital_returns.py` | Phase 6 calculations and provenance |
| `analysis/valuation.py` | Phase 7 reverse DCF/scenarios/sensitivity/verdict |
| `analysis/long_term.py` | Phase 8 moat/governance/thesis/scenarios/evidence ledger |
| `reporting/render/pdf_layout.py` | Retail/analyst PDF layout |
| `reporting/render/pdf_primitives.py` | Lower-level PDF primitives and charts |
| `reporting/render/markdown.py` | Markdown research trace |
| `reporting/terminology.py` | Non-actionable public wording |
| `reporting/news_digest.py` | Entity-relevant recent-development summary |
| `reporting/quality.py` | Report-quality checks |

The three Phase 6–8 engines live in `analysis/`, not `reporting/`, because they are display-only:
`scoring/` may import nothing but `contracts/` and `platform/`, so the code that computes a
published score structurally cannot reach them.

### Test organisation

Tests are grouped by behavior rather than mirroring every source file:

- fundamental factors, scoring, model safety, live feature parity, and LambdaMART tools;
- graph nodes, state, live runner, replay manifests, attribution, and label hysteresis;
- regime features/rules and market-native sources;
- evidence ingestion, sentiment, EXA, FMP, and degradation behavior;
- India schema, providers, pipeline, operations, screener, quality, and PIT semantics;
- ownership ingestion/overlays/promotion contracts;
- report wording, typed views, PDF layout, golden fixtures, and Phases 1–8 acceptance gates.

## Testing and validation

Run the complete suite from the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. ../venv/bin/python -m pytest tests -q
```

The supported path resolution is independent of the current shell directory. Model/report tests
also cover arbitrary-working-directory execution.

Useful focused gates:

```bash
# Long-term scoring/report phases.
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. ../venv/bin/python -m pytest \
  tests/test_phase3_scoring_policy.py \
  tests/test_phase4_operational_reliability.py \
  tests/test_phase5_research_scorecard.py \
  tests/test_phase6_capital_returns.py \
  tests/test_phase7_valuation.py \
  tests/test_phase8_long_term_analysis.py -q

# Golden typed-view and PDF contracts.
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. ../venv/bin/python -m pytest \
  tests/test_report_golden.py tests/test_pdf_report.py -q
```

Release validation artifacts are stored under `artifacts/release-evidence/<date>/` and include
baseline, coverage, score delta, period semantics, walk-forward, SLO, backup/restore, scorecard,
capital-return, valuation, concurrency, and final acceptance evidence. The representative final PDF
is `artifacts/release-evidence/2026-08-13/phase8_release_acceptance_2026-08-13.pdf`. `tests/fixtures/`
holds only the two deterministic test fixtures (`golden_india_long_term_view.json`,
`phase0_baseline.json`) — release records are audit evidence, not test inputs.

Tests that require paid/live provider access must be explicit opt-ins. The FMP diagnostic is offline
by default:

```bash
../venv/bin/python scripts/fmp_smoke_check.py
../venv/bin/python scripts/fmp_smoke_check.py --live
```

## Documentation and utility scripts

### Current operational/release documents

| Document | Use |
|---|---|
| [Long-term implementation plan](docs/implementation_plan_long_term_report.md) | Audited Phases 0–8, validation evidence, remaining gates, risk register |
| [Long-term release policy](docs/long_term_report_release_policy.md) | Supported universe, policy versions, limitations, performance contract, marketing rules |
| [India operations runbook](docs/India_Data_Ingestion_Operations_Runbook.md) | Bootstrap, schedules, checks, backups/restores, incident recovery |
| [Report quality review](docs/history/report_quality_review_2026-08-12.md) | Original report/scoring critique that drove the phased work |
| [India ingestion implementation plan](docs/India_Data_Ingestion_Layer_Implementation_Plan.md) | Canonical data-layer design and implementation history |
| [India ingestion gap audit](docs/history/India_Data_Ingestion_Critical_Gap_Audit.md) | Earlier data-layer risk/gap analysis |

The EXA/factor proposal, MVP architecture plan, and US chart-agent guide are useful design history
or future plans; they are not a declaration that every proposed feature is active.

### Utility and release scripts

| Script | Purpose |
|---|---|
| `scripts/export_indian_api_ohlc.py` | Export/inspect IndianAPI historical OHLC responses |
| `scripts/inspect_exa_news_pipeline.py` | Isolated one-stock EXA/entity/sentiment/narrative inspection |
| `scripts/probe_indianapi_indices.py` | Explicit India index endpoint probe |
| `scripts/fmp_smoke_check.py` | Offline fixtures and optional live FMP smoke checks |
| `tests/release/revalidate_phase3_period_semantics.py` | Fresh-backfill annual/interim semantics and score-delta audit |
| `tests/release/validate_phase3_scoring_policy.py` | Supported-universe score/policy validation |
| `tests/release/validate_phase4_operational_slo.py` | Cache/replay performance and zero-provider-call validation |
| `tests/release/validate_phase8_launch_concurrency.py` | Initial launch concurrency contract |
| `tests/release/validate_phase8_release.py` | Representative Phase 8 content/release acceptance |

Release validators write machine-readable evidence; they do not themselves grant product,
compliance, data-rights, or marketing approval.

## Known limitations

- Public launch remains blocked by the two organisational approvals described in
  [Current status](#current-status).
- Nifty 50 benchmark storage currently supports the one-year comparison; three- and five-year
  benchmark/excess returns remain unavailable rather than inferred.
- Related-party transaction analysis is unavailable pending a validated point-in-time source and
  parser.
- Promoter-holding direction is disclosed but unscored.
- Market-share evidence appears only when sourced. The moat output is a quantitative proxy, not a
  human analyst’s competitive-advantage judgement.
- CESC is the utility-business acceptance proxy, while the current canonical taxonomy maps it to
  `Energy`; acceptance evidence discloses this limitation.
- Industrial invested-capital and free-cash-flow DCF methods are not applied to financial-sector
  balance sheets. A separate validated financial-sector valuation method has not been implemented.
- Negative, insufficient, or structurally unstable FCF causes valuation to fail closed.
- Offline FinBERT/LLM artifacts may be absent on a host. The pipeline records a deterministic or
  neutral fallback instead of making an unrequested network call.
- The web UI does not yet expose Phase 6–8 switches even though the API and CLI do.
- Chart-analysis, standalone macro, risk, and portfolio agents are placeholders. Short-term and
  intraday horizons do not yet have those specialised agents.
- The saved US LambdaMART artifact is quarantined; deterministic research output remains available.
- Provider/source terms and display rights must be reviewed before externally distributing reports
  or source content.

## Development rules

1. Import only from `investment_research.*`; do not reintroduce imports from old sibling source
   trees such as `ai_stock_research` or `ai_stock_orchestrator`.
2. Keep large datasets and generated artifacts outside `src/` in the canonical paths.
3. Preserve point-in-time boundaries: economic period, public availability/filing date, membership
   period, sector availability, and price as-of date are distinct concepts.
4. Do not convert missing evidence to zero or silently use current data in historical runs.
5. New analytical factors start display-only and off for scoring until coverage, unit, parity, and
   walk-forward gates pass.
6. Presentation-only changes must leave combined scores, labels, scoring payloads, and replay
   digests unchanged.
7. Bump the owning policy/view/schema version whenever its public or serialized semantics change.
8. Keep user-facing language non-actionable and retain the research-only/non-personalised-advice
   disclosure.
9. Add tests for both the success path and unavailable/fail-closed path. PDF changes require render
   inspection in addition to text assertions.
10. Provider calls, paid searches, model downloads, and live refreshes must be explicit and bounded;
    ordinary report and test paths remain cache/offline first.

Before merging a scoring, data, model, or report change, run the relevant focused phase tests and
the complete suite, update deterministic fixtures intentionally, and record any promotion or release
decision separately from the technical test result.
