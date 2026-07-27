# Investment Research System

This is the general StockStartAI development worktree. It physically contains
the current fundamental research code, orchestrator/combiner/regime code, and
the complete X-MAF source tree. It is not a wrapper around the old folders and
it is not restricted to long-term analysis.

The original folders remain outside this directory only as a temporary
reference/rollback copy. New implementation work should happen here.

## Source layout

```text
src/investment_research/
├── agents/
│   ├── fundamental/       # Complete current fundamental agent
│   ├── chart_analysis/    # Reserved for chart/technical analysis
│   ├── macro/             # Reserved for future macro agents
│   ├── portfolio/         # Reserved for portfolio/suitability agents
│   └── risk/              # Reserved for future risk agents
├── config/                # Component configuration
├── data/fundamental/      # Fundamental providers and dataset builders
├── data/ownership/        # PIT ownership schemas, official connectors, store, overlays
├── data/web_search/       # Bounded EXA discovery client (not a factor parser)
├── models/fundamental/    # LambdaMART training/evaluation/runtime code
├── orchestration/         # Graph, nodes, regime, combiner, reports
├── output/fundamental/    # Ranked fundamental output
├── xmaf/                  # Complete X-MAF source, directly importable
└── paths.py               # Canonical worktree paths
ui/                        # Browser UI: HTML, CSS, and JavaScript
main.py                    # FastAPI/UI development entry point
```

All internal imports use the single `investment_research` namespace. The old
`sys.path` bridge for X-MAF is gone.

## Dataset and artifact layout

Do not put large files inside `src/`. Move datasets and trained artifacts into
the reserved paths described in [data/datasets/README.md](data/datasets/README.md)
and [artifacts/README.md](artifacts/README.md).

The runtime code resolves these locations from `investment_research.paths`, so
it does not depend on the shell's current directory. Runtime caches, logs, and
generated reports stay under `runtime/`.

## Run

From this directory:

```bash
PYTHONPATH=src python -m investment_research \
  --tickers AAPL MSFT GOOGL \
  --horizon long_term
```

Reports default to the plain-language retail layout. Request the same retail
pages plus the full evidence, reference, confidence, and diagnostics appendix
with:

```bash
PYTHONPATH=src python -m investment_research \
  --tickers AAPL MSFT GOOGL \
  --horizon long_term \
  --report-audience analyst
```

The audience choice changes presentation only. It does not change scores,
labels, replay manifests, evidence digests, or label-history decisions. The web
UI exposes the same choice as **Simple report** or **Detailed analyst report**.

The existing horizons remain supported:

```bash
PYTHONPATH=src python -m investment_research \
  --tickers AAPL MSFT \
  --horizon short_term
```

Future investment types should add their own agents/nodes and horizon policy;
they should not create another source tree.

## Run the web UI

Install the API dependencies once if they are not already available:

```bash
../venv/bin/python -m pip install -e ".[api]"
```

Then launch the application from this directory:

```bash
../venv/bin/python main.py
```

Open `http://127.0.0.1:8000`. The FastAPI routes live in
`src/investment_research/api.py`; the editable browser assets are
`ui/index.html`, `ui/styles.css`, and `ui/app.js`. API documentation is exposed
at `http://127.0.0.1:8000/docs`.

### Native model runtime

The application defaults OpenMP and numerical libraries to one native thread.
This prevents a macOS OpenMP process abort while the two LambdaMART models are
loaded. API report jobs also run in a spawned worker process, so an unexpected
native-library failure returns an HTTP error without terminating the localhost
server.

After validating a different local Python/XGBoost build, the limit can be
changed explicitly:

```bash
INVESTMENT_RESEARCH_NATIVE_THREADS=2 ../venv/bin/python main.py
```

Report workers have a 900-second default timeout. Override it with
`INVESTMENT_RESEARCH_REPORT_TIMEOUT_SECONDS` when a large live-data run needs
more time.

## Phase 0 model-data safety

Live LambdaMART scoring fails closed when its saved artifact or feature data is
not safe for the requested decision date. The policy is defined in
`config/model_safety.json` and is independent of the feature-column contract.

The current baseline intentionally:

- quarantines the US v2 artifacts until the point-in-time market-cap,
  valuation, universe-membership, and sector-history defects are rebuilt and
  revalidated;
- permits the India artifacts only conditionally and now prefers a fresh live
  price/technical frame; both live and prepared-panel fallback rows must pass
  the 120-day limit and `price_as_of_date <= rebalance_date` enforcement;
- selects prepared-panel rows only on or before the requested decision date;
- records the safety decision and findings in `source_status` and runtime
  diagnostics.

Audit a full panel before training or promotion:

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research.data.model_integrity \
  --market US \
  --panel data/datasets/us/lambdamart/v2_sector_regime/lambdamart_raw_US.parquet \
  --decision-date 2026-07-20
```

For India:

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research.data.model_integrity \
  --market INDIA \
  --panel data/datasets/india/lambdamart/v3_bhavcopy/training_inputs/lambdamart_raw_IN_prepared.parquet \
  --decision-date 2026-07-20
```

Use `--json` for CI or machine-readable output. The command exits non-zero when
it finds a blocking issue. Artifact promotion should update the safety policy
only after the repaired panel passes this audit and its walk-forward validation.
Training-panel lineage requirements explicitly separate economic period dates
from information-availability dates, including `fundamental_available_at`,
`membership_available_at`, and sector/price as-of fields.

### India live model features

India live scoring no longer depends on the March 2025 prepared panel for its
feature values. It downloads cached adjusted daily prices for the requested
tickers and a deterministic set of same-sector peers, then calls the same
rolling-feature implementation used by the bhavcopy training builder. Sector
percentiles/z-scores are calculated before narrowing back to requested tickers.

The live source populates 52 of the 54 trained features. NSE deliverable
quantity and deliverable percentage are deliberately left missing because
yfinance does not supply them. The score is withheld if row coverage drops
below 75%, a sector has too few usable peers, a requested ticker has no price
row, price data is over 10 calendar days old, or the saved-artifact safety gate
fails. Reports show whether the recommendation was model-assisted or
deterministic-only and include the precise rejection reason.

### Market-native regime inputs

US runs use SPY, VIX, and FRED. India runs use Nifty 50 (`^NSEI`), India VIX
(`^INDIAVIX`), and never substitute US rates. To enable the optional India
rate/macro classification, point the runtime at an RBI/DBIE CSV:

```bash
export INVESTMENT_RESEARCH_INDIA_MACRO_PATH=/absolute/path/to/rbi_macro.csv
```

The CSV requires `date` and `repo_rate`. Optional `ten_year_yield` and
`two_year_yield` columns enable the yield-curve slope. Without that file, the
India rate and macro sub-regimes remain explicitly `UNKNOWN`; equity and
volatility classification still run with India-native market data.

Recommendation confidence now reflects evidence availability as well as the
base fundamental score. Missing/quarantined model output, market-wide peer
fallbacks, small peer groups, stale annual statements, missing or low-conviction
sentiment, missing ownership evidence, and weak regime confidence can only
reduce confidence. Each component is listed in the report.

### FMP Stable live fallback

Live fundamentals and price history use this provider ladder:

1. yfinance remains primary;
2. Financial Modeling Prep Stable fills only missing fields, or becomes the
   live source when yfinance fails completely;
3. an authorized Screener import remains the final operator-controlled
   fundamentals fallback.

Configure either supported environment variable (the value is never written to
logs or source-status strings):

```bash
export FMP_API_KEY="..."
# FINANCIAL_MODELING_PREP_API_KEY is also accepted.
```

For India, the resolver tries the original NSE/BSE symbol first and records the
actual FMP symbol in snapshot provenance. Annual and quarterly income,
balance-sheet, and cash-flow records go through the same normalization, interim
TTM overlay, quality scoring, and factor formulas as yfinance. FMP price history
uses its own cache namespace, so a fallback is visible as `fmp_fallback` or
`fmp_cache`.

## Factor and ownership Phases 1–3

Phase 1 adds one shared implementation of these statement-derived factors:

- total-asset growth, capex intensity, and accruals;
- shares-outstanding change, dividend yield, and net buyback yield;
- strict nine-component Piotroski F-score and standard public-company Altman Z.

The formulas live in
`src/investment_research/data/fundamental/factor_definitions.py` and are called
by both live `FundamentalSnapshot` feature construction and the historical SEC
builder. Missing components produce missing factors—there is no partial-score
imputation. Piotroski and Altman are suppressed for financial-sector balance
sheets. Historical US market cap is now `PIT adjusted close × filed shares`;
the automatic historical fallback to current yfinance fundamentals is disabled.

The new factors participate in the deterministic peer score. They are emitted
into future training panels, but the existing US LambdaMART artifact remains
quarantined: it must be rebuilt, pass the parity harness, and improve
walk-forward IC/NDCG before `config/model_safety.json` is changed.

Phase 2 adds a separate ownership store under `data/ownership/`. The schema
keeps ownership quarter-end `as_of_date` distinct from public `filing_date`.
Every runtime lookup filters on `filing_date <= decision_date`. Supported
records are quarterly ownership snapshots, NSE bulk/block deals, SEC Form 4
transactions, and CUSIP-mapped 13F holdings. Parsers reject malformed dates,
percentages, unknown deal sides, and unmapped 13F identifiers.

Phase 3 loads the cached ownership store into the combiner as a bounded runtime
overlay and adds an ownership section to reports. Promoter pledge can reduce
score/confidence; promoter-holding changes and bulk/block/insider direction are
surfaced as evidence. Promoter-holding direction is deliberately not scored
because the proposal identifies its empirical sign as unresolved.

## Factor parity Phases 4–6

Phase 4 is implemented as a versioned candidate feature path; it does not
rewrite the feature lists in the currently promoted artifacts. US historical
rows now receive the same 1–12 month momentum, volatility, drawdown, moving
average, 52-week, and volume factors used by India. Training and live US
inference call the same rolling implementation. India bhavcopy rows can join a
normalized fundamental history only when every record has both
`fundamental_period_end` and the later public `fundamental_available_at` date.
The join always uses `fundamental_available_at <= rebalance_date`.

The normalized India fundamental input may be CSV or parquet and must contain
`ticker` (or `symbol`), `fundamental_period_end` (or `period_end`), and
`fundamental_available_at` (or `filing_date`). Factor fields use the canonical
names emitted by the dataset builder. A filing date before its fiscal period
end is rejected. Example:

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research.data.fundamental.datasetBuilder \
  --market IN --price-provider bhavcopy \
  --bhavcopy-price-store /path/to/prices.parquet \
  --india-membership-history /path/to/membership.parquet \
  --benchmark-store /path/to/nifty500.parquet \
  --india-fundamental-history /path/to/pit_fundamentals.parquet \
  --output-dir data/datasets/india/lambdamart/phase4_candidate
```

`--require-pit-fundamentals` is available for a controlled complete-case
experiment, but it is not the default: dropping companies with missing history
can add a new survivorship/coverage bias. The build report records fundamental
availability and fails its configured-source gate when a supplied store joins
no records.

Phase 5 derives raw, unsigned ownership inputs from the existing SQLite store:
promoter/pledge/FII/DII/MF/public/institutional levels and quarter changes,
30-day signed deals, 90-day Form 4 purchases/sales, and filing-gated 13F
changes. Amendments replace the same manager/CUSIP/quarter position rather than
being double counted. No sign is imposed on promoter holding change.

Prepare a narrow candidate panel before using the existing walk-forward and
final trainers:

```bash
# Phase 4 (repeat separately for US and India)
PYTHONPATH=src ../venv/bin/python -m investment_research.models.fundamental.prepare_phase_panel \
  --phase 4 --market INDIA \
  --input-panel /path/to/lambdamart_raw_IN.parquet \
  --output-panel /path/to/lambdamart_phase4_IN.parquet

# Phase 5 always rebuilds ownership from the filing-dated store.
PYTHONPATH=src ../venv/bin/python -m investment_research.models.fundamental.prepare_phase_panel \
  --phase 5 --market INDIA \
  --input-panel /path/to/lambdamart_raw_IN.parquet \
  --ownership-store runtime/cache/ownership_live.sqlite \
  --output-panel /path/to/lambdamart_phase5_IN.parquet
```

The preparer rejects missing feature families, future availability timestamps,
duplicate query/ticker rows, zero ownership evidence, and ownership evidence
without availability lineage. It writes the exact feature whitelist and a
validation report beside the panel. Those outputs are candidates only: both
markets still require full walk-forward IC/NDCG comparison and historical/live
parity before artifact or safety-policy promotion. Phase 5 additionally
requires Phase 3 signal evidence. A Phase 5 live contract fails closed when its
PIT ownership store or requested-ticker evidence is absent.

Phase 6 replaces literal cross-market column parity with a common semantic
factor core. Both markets target size, profitability/quality, growth,
investment, balance-sheet safety, valuation, earnings quality/distress,
shareholder yield, momentum, volatility/drawdown, trend, liquidity, and
peer-relative families. The columns inside a family may differ where the
underlying disclosure regime differs. India retains delivery liquidity; the US
retains its market-regime inputs.

Ownership is excluded from the Phase 6 core by default. Candidate mode adds a
shared institutional-ownership family and preserves market extensions: India
promoter/pledge/FII/DII/MF/public/bulk-deal fields, and US insider/13F fields.
The other market's disclosure columns are rejected rather than filled with
artificial zeros.

```bash
# Common core plus market extensions, without ownership.
PYTHONPATH=src ../venv/bin/python -m investment_research.models.fundamental.prepare_phase_panel \
  --phase 6 --market INDIA --ownership-mode exclude \
  --input-panel /path/to/lambdamart_raw_IN.parquet \
  --output-panel /path/to/lambdamart_phase6_core_IN.parquet

# Build the ownership candidate used for a like-for-like walk-forward run.
PYTHONPATH=src ../venv/bin/python -m investment_research.models.fundamental.prepare_phase_panel \
  --phase 6 --market INDIA --ownership-mode candidate \
  --input-panel /path/to/lambdamart_raw_IN.parquet \
  --ownership-store runtime/cache/ownership_live.sqlite \
  --output-panel /path/to/lambdamart_phase6_ownership_candidate_IN.parquet
```

Ownership promotion requires a separate baseline and ownership-candidate
walk-forward run with identical folds, label, query unit, relevance bins, and
query count. The evidence command defaults to at least three years and 12
queries of PIT ownership history, 50% evidence coverage, five folds,
non-negative rank-IC and NDCG@10 deltas, and positive rank IC in at least half
of candidate folds:

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research.models.fundamental.ownership_promotion \
  --market INDIA \
  --candidate-panel /path/to/lambdamart_phase6_ownership_candidate_IN.parquet \
  --baseline-summary /path/to/core/walk_forward_summary.json \
  --candidate-summary /path/to/ownership/walk_forward_summary.json \
  --output /path/to/ownership_promotion_evidence.json

# This mode is rejected unless the evidence file passed and matches the market.
PYTHONPATH=src ../venv/bin/python -m investment_research.models.fundamental.prepare_phase_panel \
  --phase 6 --market INDIA --ownership-mode promoted \
  --input-panel /path/to/lambdamart_raw_IN.parquet \
  --ownership-store runtime/cache/ownership_live.sqlite \
  --ownership-promotion-evidence /path/to/ownership_promotion_evidence.json \
  --output-panel /path/to/lambdamart_phase6_promoted_IN.parquet
```

Final training must receive the same
`--ownership-promotion-evidence` file whenever its selected feature set
contains ownership. The trainer copies it into the artifact bundle as
`ownership_promotion_evidence.json`. Both the live feature-contract loader and
the model scorer refuse an ownership artifact when that file is absent,
failed, market-mismatched, internally inconsistent, or does not approve every
selected ownership field. No existing production artifact or model-safety
policy is changed by the Phase 6 candidate workflow.

### Ownership ingestion

The default database is `runtime/cache/ownership_live.sqlite`.

```bash
# SEC requires a descriptive application/contact header; it is not an API key.
export SEC_USER_AGENT="StockStartAI research contact@example.com"

PYTHONPATH=src ../venv/bin/python -m investment_research.data.ownership.cli \
  sec-form4 --ticker AAPL --cik 320193 --since 2026-01-01

PYTHONPATH=src ../venv/bin/python -m investment_research.data.ownership.cli \
  nse-shareholding --ticker RELIANCE

PYTHONPATH=src ../venv/bin/python -m investment_research.data.ownership.cli \
  nse-deals --ticker RELIANCE

PYTHONPATH=src ../venv/bin/python -m investment_research.data.ownership.cli \
  nse-insider --ticker RELIANCE --since 2026-04-27 --until 2026-07-26

# Read-only coverage check for the exact decision date.
PYTHONPATH=src ../venv/bin/python -m investment_research.data.ownership.cli \
  status --as-of 2026-07-21 --tickers RELIANCE.NS,TCS.NS
```

NSE web endpoints are undocumented and cookie/rate-limit sensitive. Ingestion
failures do not escape into live scoring; the previous cache remains usable and
the source status reports ownership as unavailable when no filed evidence is
present.

For a current-date India run with live refresh enabled, the orchestration
retrieval stage refreshes NSE shareholding, market-wide bulk/block deals, and
Regulation 7(2) insider disclosures before the scoring graph begins. Historical
or replay dates never receive current NSE data. Retrieval failures are
non-blocking and leave the previous point-in-time cache usable. The commands
above remain useful for a manual refresh and `status` verification. The report
lists every requested ticker, evidence counts or the exact unavailable reason,
and states when ownership made no score adjustment.

### EXA search boundaries

EXA is enabled automatically when a valid key is present. Keep the key in the
process environment or the worktree `.env` file:

```bash
export EXA_API_KEY="..."
# Optional comma-separated source restriction for news:
export EXA_NEWS_INCLUDE_DOMAINS="reuters.com,nseindia.com,bseindia.com"
```

Set `INVESTMENT_RESEARCH_ENABLE_EXA=false` to explicitly disable paid EXA
calls. An explicit `true` remains supported but is no longer required. The web
app, unified CLI, X-MAF CLI, and ownership CLI all load the worktree `.env`
without overriding values already exported by the process. Use
`INVESTMENT_RESEARCH_ENV_FILE` when a deployment mounts it elsewhere.

The news feeder uses `runtime/cache/news_live.sqlite` as a read-through cache.
Each UTC day it runs a core earnings query plus one deterministic rotating
secondary query, with at most 10 results per query. Successful empty searches
create coverage checkpoints, so repeating the same scan on the same day makes
no paid calls. The default UTC-day budget is `$1.00`; configure it with
`EXA_DAILY_BUDGET_USD`. Invalid or negative values disable paid calls.

```bash
# Build canonical names from the NSE constituent loader, project US names,
# and the shipped operator aliases for non-constituent coverage.
PYTHONPATH=src ../venv/bin/python -m investment_research.data.news.cli \
  aliases build \
  --nse-csv ../data/raw/nse/current/ind_nifty500list.csv \
  --operator-csv config/company_aliases.csv

PYTHONPATH=src ../venv/bin/python -m investment_research.data.news.cli \
  fetch AARTIPHARM.NS RELIANCE.NS --lookback-days 30

PYTHONPATH=src ../venv/bin/python -m investment_research.data.news.cli status
PYTHONPATH=src ../venv/bin/python -m investment_research.data.news.cli costs
```

To inspect exactly what EXA pulls for one stock and then pass the returned
signals through the sentiment pipeline, use the separate inspection database:

```bash
../venv/bin/python scripts/inspect_exa_news_pipeline.py SUZLON.NS

# Show feeder/query/article data without loading FinBERT or calling Tier 2.
../venv/bin/python scripts/inspect_exa_news_pipeline.py \
  SUZLON.NS --fetch-only

# Machine-readable output for comparisons or test evidence.
../venv/bin/python scripts/inspect_exa_news_pipeline.py \
  SUZLON.NS --json
```

The script defaults to `runtime/cache/news_inspection.sqlite` and a `$0.05`
UTC-day budget. Repeating the same request on the same day uses its persisted
coverage checkpoints, so it should make zero additional paid calls. It prints
generated queries, entity aliases, acceptance/discard counts, cost, article
metadata and excerpts, Tier-0/Tier-1 survivors, and the final sentiment output.
At the end it asks the configured local Ollama model for a grounded, cited news
summary and writes a timestamped Markdown report under
`runtime/reports/news_inspection/`. The report always includes deterministic
query diagnostics and a source appendix; if Ollama is unavailable, those
sections are still written with a deterministic summary and a visible fallback
reason. If the first LLM draft omits or misnumbers `[N]` source citations, the
script performs one bounded citation-repair pass using the same source payload
and accepts the result only after validating it again. Use
`--summary-model MODEL`, `--summary-output /path/report.md`, or
`--no-markdown-summary` to control this step. It never prints API keys or request
headers.

`config/news_domain_policy.json` controls official/high/low credibility and
blocked domains. The shipped blocklist is empty. Set
`EXA_NEWS_QUERY_MODE=legacy` to roll back to the former single generic query.

Local Ollama explanations use a 30-second request timeout by default. Set
`COMBINER_OLLAMA_TIMEOUT_SECONDS` to a positive number to tune it for the local
model and hardware. If Ollama is unavailable or still times out, the combiner
continues with its deterministic explanation.

The client caps result/content sizes, uses connect/read timeouts, caches exact
duplicate requests, and drops results without an exact publication timestamp.
Filing discovery is restricted to `sec.gov`,
`nseindia.com`, `nsearchives.nseindia.com`, and `bseindia.com`:

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research.data.ownership.cli \
  locate --ticker RELIANCE.NS --market INDIA --filing-type "shareholding pattern"
```

Search output is only a document locator or narrative source. Search snippets
are never parsed into ownership fields or model factors; a dedicated official-
document parser must normalize the located filing.

### Authorized runtime fundamentals import

Screener pages are not scraped. Authorized operator-provided CSV or XLSX files
can be imported into `runtime/cache/screener_import.sqlite`:

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research.data.screener_import.cli \
  import /path/to/fundamentals.csv --kind fundamentals

PYTHONPATH=src ../venv/bin/python -m investment_research.data.screener_import.cli \
  import /path/to/shareholding.csv --kind shareholding

# XLSX uses sheets named fundamentals and/or shareholding. Install the optional
# dependency with: pip install -e '.[screener-xlsx]'
PYTHONPATH=src ../venv/bin/python -m investment_research.data.screener_import.cli \
  import /path/to/authorized-export.xlsx
```

Yfinance remains primary. Imported statement values fill missing runtime fields
only; direct ratios are last-resort fallbacks, and disagreements above 10% are
reported without changing populated yfinance values. Imported ownership is used
only when no official NSE ownership snapshot is available. Availability is the
actual import date, regardless of any timestamp column in the source file. None
of these imported values enter a training panel.

### Sentiment and explanation degradation

Sentiment ingestion records a status and reason for every feeder. India symbols
skip the US-only Alpaca and FMP calls while retaining Yahoo, EXA, and Reddit.
When a search returns no matching evidence, the orchestrator retries once with
a wider but still bounded lookback (maximum 30 days). The report shows both
attempted windows and feeder-level loaded/empty/unavailable/error states.

Missing transcript evidence is rendered as `N/A (no transcript)`—it is not
described as low deception risk. Sentiment changes to the recommendation are
scaled by the sentiment engine's conviction, so thin evidence has bounded
impact.

Ollama explanations are optional. If enabled and the local request fails, the
deterministic explanation remains the output and the report records the chosen
model, exception type, and concise fallback reason.

## Test

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. ../venv/bin/python -m pytest -q
```

The focused provider test script is offline by default:

```bash
../venv/bin/python scripts/test_fmp_pipeline.py

# Opt-in authenticated smoke checks:
../venv/bin/python scripts/test_fmp_pipeline.py --live
../venv/bin/python scripts/test_fmp_pipeline.py --live --include-nse
```

X-MAF tests are under `tests/xmaf/`. Heavy ML dependencies are optional; the
current sentiment engine retains its deterministic fallbacks when they are not
installed.

## Development rule

Import only from `investment_research.*`. Do not add new imports from
`ai_stock_research`, `ai_stock_orchestrator`, or the old top-level `src`
package. This keeps this directory independently movable and testable.
