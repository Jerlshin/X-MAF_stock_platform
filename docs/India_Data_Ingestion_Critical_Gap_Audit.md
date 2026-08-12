# India Data Ingestion: Critical Integration and Readiness Audit

**Audit date:** 2026-08-11  
**Scope:** India data ingestion, agent wiring, IndianAPI coverage, screener/history, backend/UI integration, and final-report correctness  

> **Remediation update — 2026-08-12:** The regime blocker described in this audit has been patched.
> The store now has ranked official NSE daily index bars and PIT RBI macro observations; the
> coordinator refreshes NIFTY 50/INDIA VIX and a single official RBI/DBIE export independently of
> IndianAPI; the India regime adapter supplies OHLC, VIX, repo-rate change, and the exact 2Y/10Y
> curve to the classifier; and India cache-only/runtime execution no longer falls through to
> Yahoo/FRED. Production activation still requires pinning and validating `INDIA_RBI_MACRO_URL`
> (or one domain-bounded Exa discovery) and completing a live NSE/RBI refresh.
**Related documents:**

- `docs/India_Data_Ingestion_Layer_Implementation_Plan.md`
- `docs/India_Data_Ingestion_Operations_Runbook.md`

## 1. Purpose

This document records what is implemented, what is only partially implemented, and what remains
unverified or incomplete after the India data-ingestion work completed so far.

It deliberately distinguishes between:

1. **Code implemented** — classes, repositories, parsers, routes, or workflow nodes exist.
2. **Test verified** — focused automated tests pass, normally with seeded or mocked data.
3. **Production verified** — a live provider run completed successfully and persisted the expected
   normalized data.
4. **End-to-end verified** — the application generated a real India report through `main.py`, the
   backend, and the UI using the new repository-backed workflow.

Code completion alone is not sufficient for production readiness.

## 2. Status legend

| Status | Meaning |
|---|---|
| **Done** | Implemented and adequately verified for the stated requirement |
| **Partial** | Important parts exist, but bypasses, missing coverage, or unverified behavior remain |
| **Not done** | Required behavior is absent or the production acceptance condition has not been met |
| **Blocked** | Work exists but cannot currently complete because a preceding defect prevents it |

## 3. Executive conclusion

The four requested readiness requirements are **not fully complete**.

| Critical requirement | Current status | Summary |
|---|---|---|
| All agents use the new reliable ingestion layer | **Partial** | Core India workflow nodes use repository adapters, but price features, charts, ownership refresh, regime fallback, and some news paths can still bypass the new store |
| Workflow uses the full required IndianAPI data set | **Partial / blocked** | A broad endpoint catalog and parsers exist, but the normal report preflight requests only a subset; several endpoints are not invoked, and recent live ingestion runs failed |
| Screener provides complete five-year graphs and company names | **Partial** | The backend supports `5y`, but the UI has no explicit 5Y control; price and name coverage are incomplete, and legacy screener pagination is inconsistent |
| `main.py`, backend, UI, and final analysis are fully connected and correct | **Partial** | Structural wiring and focused tests pass, but no successful post-implementation production India report proves the complete new workflow |

**Overall readiness decision:** do not mark the India ingestion project fully production-complete yet.
The architecture is substantially implemented, but the remaining bypasses and failed production
ingestion runs are material correctness issues.

## 4. Requirement 1 — All agents must use the new data ingestion layer

### 4.1 What is done

The main India orchestration path includes a repository-backed preflight and adapters:

| Workflow component | Implemented path | Status |
|---|---|---|
| India coverage preflight | `prepare_india_coverage` runs before agent loaders in `orchestration/live_runner.py` | **Done in code** |
| Fundamental evidence | Uses `IndiaFundamentalAdapter` | **Done in code** |
| Regime evidence | Attempts `IndiaRegimeAdapter` first | **Done in code** |
| Ownership evidence | Attempts `IndiaOwnershipAdapter` first | **Done in code** |
| Sentiment evidence | Uses `IndiaStoredEvidenceFeeder` | **Done in code** |
| Combiner/report context | Receives India coverage, ownership, regime, and sentiment state | **Done in code** |

The cache-only fixture pipeline also proves that repository data can reach fundamental, sentiment,
regime, ownership, combiner, and report stages without provider calls.

### 4.2 What is not fully done

The following paths still bypass, duplicate, or fall back outside the new India store:

1. **Live India model price features still use `MarketDataService`.**
   `agents/fundamental/live_india_feature_builder.py` fetches price history through the older market
   data service, which can use yfinance/FMP rather than the canonical India `PriceRepository`.

2. **Report/PDF chart prices still use `MarketDataService`.**
   `orchestration/reports/pdf_report.py` and the PDF save path in `orchestration/live_runner.py`
   fetch chart data independently of the new repository.

3. **Current India ownership refresh still has a parallel legacy path.**
   `orchestration/live_runner.py` constructs and invokes `NseOwnershipFetcher` with a separate
   ownership SQLite store. This weakens the guarantee that the ownership agent consumes one
   normalized, provenance-controlled source.

4. **Regime can fall back to the older market-data service.**
   When stored NIFTY/VIX evidence is unavailable, the workflow may fetch outside the new ingestion
   layer instead of failing or explicitly declaring degraded coverage.

5. **Some report news content still comes from the older accumulated EXA/news store.**
   Stored IndianAPI evidence reaches sentiment, but it is not yet the single authoritative evidence
   path for every report news section.

### 4.3 Requirement decision

**Status: Partial.** The adapters and state wiring are present, but it is not yet true that *all*
agents and report components use the new ingestion layer exclusively.

### 4.4 Completion criteria

This requirement is complete only when:

- India model features read price history from `PriceRepository`.
- Interactive and PDF charts read the same canonical repository history.
- The parallel `NseOwnershipFetcher` path is removed or made an ingestion producer whose output is
  normalized into the same repository before agent consumption.
- Regime and sentiment fallbacks are explicitly governed by the coverage policy and provenance is
  visible in the run manifest.
- A cache-only end-to-end test fails if any India agent attempts yfinance, FMP, or direct legacy NSE
  access.

## 5. Requirement 2 — Use the full required IndianAPI data set

### 5.1 What is done

The IndianAPI endpoint catalog contains broad provider coverage, including:

- batch quotes and single quote;
- intraday data;
- company/stock profile;
- historical statistics and historical series;
- financial statements;
- indices;
- news, announcements, corporate actions, and ratings;
- ConCalls, documents, and annual reports;
- forecasts and analyst targets;
- trending, most-active, price-shocker, and 52-week market lists.

Defensive parsers, raw-payload lineage, normalized repositories, budget controls, freshness rules,
and provider accounting have been implemented for the major data families.

### 5.2 What the normal report workflow currently requests

The regular India report preflight in `orchestration/live_runner.py` requests only:

- `daily_bars`;
- `fundamentals`;
- `ownership`;
- `company_evidence`;
- `regime_indices`.

The coordinator can request other data families, but only when their optional capabilities are
explicitly selected:

| Data family | Coordinator support | Requested by normal report preflight |
|---|---:|---:|
| Company/profile | Yes | Yes, through fundamentals/evidence |
| Historical stats/series | Yes | Yes, through fundamentals |
| Forecasts/targets | Yes | Yes, through fundamentals |
| News/announcements/actions | Yes | Yes, through company evidence |
| Documents/annual reports/ratings | Yes | Yes, through company evidence |
| ConCalls/transcripts | Yes | **No** — requires `transcripts` |
| Batch screener quotes | Yes | **No** — requires `screener_quotes` |
| Market movers | Yes | **No** — requires `market_movers` |
| Financial statement endpoint | Catalogued | **Not invoked by coordinator** |
| Single-quote endpoint | Catalogued | **Not invoked by coordinator** |
| Intraday endpoint | Catalogued | **Not invoked by coordinator** |

Using every endpoint on every report is neither necessary nor quota-safe. The actual requirement
should be interpreted as: **use every data family required for correct analysis, with freshness,
budget, and availability rules explicitly defined.** Under that interpretation, statements and
transcripts are material gaps for company analysis, while quotes/movers/intraday should be connected
where their relevant product features require them.

### 5.3 Production ingestion failures

The production ingestion database records two failed coverage runs:

1. A corporate-action persistence failure:

   `UNIQUE constraint failed: corporate_actions.symbol, action_type, ex_date, source_record_id, source`

2. A provider request failure:

   `HTTP 422 from historical_stats`

The first live `/stock` payload for RELIANCE was fetched and normalized far enough to produce one
company snapshot and 41 financial periods. The wider coverage transaction did not successfully
populate the expected evidence tables.

### 5.4 Observed normalized production coverage

| Table/data family | Observed rows | Readiness interpretation |
|---|---:|---|
| `company_snapshots` | 1 | Only minimal live company coverage |
| `financial_periods` | 41 | Data exists for the one fetched company payload |
| `shareholding_patterns` | 0 | Ownership not production-populated |
| `corporate_actions` | 0 | Blocked by idempotency failure |
| `announcements` | 0 | Not production-populated |
| `credit_ratings` | 0 | Not production-populated |
| `company_documents` | 0 | Not production-populated |
| `transcripts` | 0 | Not production-populated |
| `analyst_snapshots` | 0 | Not production-populated |
| `index_levels` | 0 | Regime data not production-populated |
| `live_quotes` | 0 | Quote refresh not production-populated |
| `market_movers` | 0 | Movers not production-populated |
| `screener_snapshots` | 2,773 | Materialized snapshots exist |
| `raw_payloads` | 1 | One successful provider payload retained |
| `provider_usage` | 0 | Live accounting not demonstrated in the observed store |
| `ingestion_runs` | 2 | Both observed runs failed |

### 5.5 Requirement decision

**Status: Partial and operationally blocked.** Endpoint definitions and most parsing/storage code
exist, but the normal report does not request the full required analytical set and live persistence
has not completed successfully.

### 5.6 Completion criteria

- Make corporate-action writes idempotent for repeated/bundled records.
- Correct the `historical_stats` request contract causing HTTP 422.
- Define a report capability matrix identifying which endpoint/data family each agent requires.
- Connect statements and transcripts to the appropriate report analysis path.
- Connect quotes, movers, and intraday data only to features that require them, with quota-aware
  schedules.
- Run a successful live coverage ingestion and confirm non-zero normalized rows for every required
  data family.
- Confirm provider usage and ingestion-run accounting are persisted.

## 6. Requirement 3 — Screener, five-year graph, and stock names

### 6.1 What is done

- The backend `HistoryPeriod` supports `1m`, `3m`, `6m`, `1y`, `3y`, `5y`, and `max`.
- The history endpoint filters stored price bars by the selected period.
- Screener rows can display `stock.name` along with the ticker.
- The chart title can display both symbol and company name.
- The price store contains more than five years of market history overall.

### 6.2 What is incomplete

1. **The UI has no explicit 5Y button.**
   The current controls are 1M, 3M, 6M, 1Y, 3Y, and Max. Although the backend accepts `5y`, users
   cannot select it directly.

2. **The UI uses the legacy screener route.**
   `ui/screener.js` calls `/api/india/screener`, not the richer canonical materialized
   `/api/screener` path.

3. **Five-year coverage is not complete for all symbols.**
   The observed store contains:

   - 4,018 symbol records;
   - 3,469 symbols with at least one daily price;
   - 549 symbols with no daily price;
   - 4,256,825 daily price bars;
   - an overall stored date range of 2016-08-09 through 2026-08-07;
   - 1,687 symbols whose individual stored history spans at least five calendar years;
   - 1,236 official sessions in the latest five-year window;
   - 776 symbols with at least 99% of those sessions;
   - 894 symbols with at least 95% of those sessions.

   Large liquid examples such as RELIANCE, TCS, and HDFCBANK each had all 1,236 rows in the measured
   five-year window. That does not establish five-year coverage for every listed symbol; IPOs,
   inactive/delisted records, SME listings, and symbols without imported history require explicit
   handling.

4. **Company-name coverage is incomplete.**

   - 3,110 of 4,018 symbols have a stored company name.
   - 2,562 of 3,469 priced symbols have a company name.
   - 907 priced symbols currently fall back to the ticker.
   - The 480-symbol report selector source was observed with name equal to ticker for all 480 rows,
     because its panel/membership source does not carry `company_name` correctly.

5. **Legacy screener pagination count is incorrect.**
   The result query joins symbols to their latest price, but the count query counts all matching
   symbol rows without the same price requirement. The UI may report 4,018 results while only 3,469
   are displayable, creating empty or inconsistent final pages.

6. **Symbol activity is not trustworthy.**
   All 4,018 observed symbols are marked active, even though the directory contains entries that
   should be classified as inactive, delisted, new, or lacking tradable price coverage.

### 6.3 Requirement decision

**Status: Partial.** The graph backend can serve five years, and the UI supports company-name fields,
but the user-facing 5Y control, complete name enrichment, correct pagination, canonical screener
route, and clearly defined historical coverage policy remain unfinished.

### 6.4 Correct definition of “five years for all stocks”

The system should not fabricate five years for a stock that listed less than five years ago. A
production acceptance rule should classify each active stock as one of:

- **Complete 5Y:** at least the accepted percentage of official sessions over five years.
- **Complete since listing:** history begins at or near the verified listing date and covers the
  available period.
- **Incomplete/gapped:** missing sessions exceed the allowed threshold.
- **No history:** symbol is listed in the directory but has no canonical price bars.
- **Inactive/not eligible:** delisted, suspended, SME-excluded, or otherwise outside the active
  screener universe.

The UI should show this coverage status rather than silently presenting a short or empty graph as a
complete five-year history.

### 6.5 Completion criteria

- Add an explicit 5Y chart control and send `period=5y`.
- Route the UI through the canonical materialized screener API.
- Fix the count query so pagination applies the same latest-price join and filters as the data query.
- Populate company names for active priced symbols and for the report ticker selector.
- Replace the blanket `is_active=1` state with verified active/inactive universe rules.
- Add coverage metadata to the history response and UI.
- Define acceptance separately for five-year-listed securities and newer IPOs.

## 7. Requirement 4 — `main.py`, backend, UI, and final-report correctness

### 7.1 What is connected

The structural application flow is present:

```text
main.py
  -> investment_research.api FastAPI application
  -> POST /api/report
  -> run_live_pipeline
  -> fundamental / ingestion / regime / sentiment / combiner / report graph
  -> retail/API serialization
  -> UI report rendering
```

Specific wiring verified in code:

- `main.py` loads the application entry point.
- `src/investment_research/api.py` constructs FastAPI and mounts the UI.
- `POST /api/report` invokes the live pipeline worker.
- `ui/app.js` calls `/api/report` and renders returned report Markdown.
- `retail_view.py` builds the UI-facing report representation.
- Coverage and evidence objects can flow into combiner/report state.

### 7.2 Automated verification completed

The focused integration set passed:

```text
tests/test_india_pipeline_wiring.py
tests/test_india_screener_api.py
tests/test_api_ui.py
tests/test_pdf_report.py
tests/test_retail_report_view.py

Result: 17 passed, 1 warning
```

This proves important static wiring and seeded-data behavior.

### 7.3 What remains unproven or incorrect

1. **No successful post-implementation production India report was found.**
   Existing India orchestrator reports/manifests predate the 2026-08-11 ingestion changes.

2. **The two observed production ingestion runs failed.**
   Therefore a live report cannot yet prove complete repository-backed evidence coverage.

3. **The successful pipeline tests use seeded repository fixtures.**
   They demonstrate integration contracts, not the correctness or completeness of current live data.

4. **The UI API test does not prove a successful real report.**
   The observed `/api/report` test validates graceful failure for a no-cache test symbol, rather than
   a successful report created from production-normalized India evidence.

5. **Report and PDF price paths still bypass the canonical repository.**
   Consequently the report can combine evidence produced from different price sources or as-of
   timestamps.

6. **Ticker-only presentation remains in report-facing paths.**
   Some cards and retail-view fields still use the ticker without a resolved company name.

### 7.4 Requirement decision

**Status: Partial.** The application is structurally connected, and focused tests pass, but final
analysis correctness is not production-proven under the new ingestion workflow.

### 7.5 Completion criteria

- Complete a successful live ingestion for a representative large-, mid-, and small-cap sample.
- Start the application through `main.py` and request reports through `/api/report`.
- Verify every report section declares its data source, as-of time, and coverage state.
- Confirm no India agent or chart performs an untracked external data fetch during the run.
- Verify report numbers against the normalized database for prices, fundamentals, ownership,
  actions, analyst evidence, news, and regime indices.
- Persist a post-implementation run manifest proving repository-backed inputs.
- Inspect the same report in the browser UI and the generated PDF.

## 8. Critical defects and risks

| Priority | Issue | Impact | Required action |
|---|---|---|---|
| **P0** | Corporate-action unique-key/idempotency failure | Aborts company-evidence persistence | Make bundled/repeated action upserts idempotent and add regression fixtures |
| **P0** | `historical_stats` returns HTTP 422 | Blocks fundamental coverage ingestion | Correct parameters/request contract and pin a sanitized live response fixture |
| **P0** | Canonical repository is bypassed for live features and charts | Conflicting data/provenance can enter one report | Replace India `MarketDataService` reads with `PriceRepository` reads |
| **P0** | No successful post-change production report | Final correctness is unproven | Run live ingestion, API report, UI, manifest, and PDF acceptance sequence |
| **P1** | Parallel ownership store/fetcher | Two sources of truth | Consolidate ownership into the new repository workflow |
| **P1** | Statements/transcripts not requested by normal report | Material evidence omitted | Add them to the report capability plan with freshness/quota rules |
| **P1** | Screener count query differs from result query | Incorrect totals and empty pages | Apply identical joins and filters to count and data queries |
| **P1** | Company names incomplete | Ticker-only display for many stocks | Enrich active priced universe and report-selector records |
| **P1** | Active-symbol classification is inaccurate | Coverage metrics and screener universe are misleading | Implement verified universe lifecycle rules |
| **P2** | UI lacks explicit 5Y control | Backend capability is hidden | Add 5Y button and history coverage state |
| **P2** | UI uses legacy screener route | New materialized data is not fully used | Migrate UI to canonical `/api/screener` contract |

## 9. Recommended completion order

Work should proceed in this dependency order:

1. **Repair live ingestion blockers.**
   Fix corporate-action idempotency and the `historical_stats` 422 request.

2. **Establish one authoritative data path.**
   Move India live model features and all charts to `PriceRepository`; consolidate ownership and
   govern all fallbacks.

3. **Complete the report capability matrix.**
   Define and request statements, transcripts, analyst data, company evidence, regime data, and any
   required quote/intraday/mover data by report feature.

4. **Run and verify production backfill.**
   Confirm successful run status, usage accounting, raw lineage, and non-zero normalized coverage.

5. **Correct screener universe and presentation.**
   Fix activity classification, pagination, company-name enrichment, canonical API usage, and the 5Y
   UI control.

6. **Perform end-to-end acceptance through `main.py`.**
   Generate real reports through the API, inspect UI and PDF results, reconcile values to the store,
   and preserve the successful manifest.

7. **Update the implementation plan status only after acceptance.**
   Phase percentages should distinguish code-complete, test-verified, live-verified, and end-to-end
   verified states.

## 10. Verification command sequence

Run commands from the application directory:

```bash
cd /Users/sayansen/Documents/StockStartAI/investment_research_system
source ../venv/bin/activate
export PYTHONPATH=src
```

The earlier `zsh: no matches found` error means the command was run from a directory where the
pattern matched no files. Confirm the available India tests first:

```bash
find tests -maxdepth 1 -type f -name 'test_india*.py' -print | sort
```

Run the focused static integration checks:

```bash
python -m pytest -q \
  --ignore=.env \
  --ignore=.env.example \
  --ignore=../.env \
  --ignore=../.env.example \
  tests/test_india_pipeline_wiring.py \
  tests/test_india_screener_api.py \
  tests/test_api_ui.py \
  tests/test_pdf_report.py \
  tests/test_retail_report_view.py
```

After the preceding command lists matching files, run the India test set. Leave the wildcard
unquoted so zsh expands it to the actual filenames before invoking pytest:

```bash
python -m pytest -q \
  --ignore=.env \
  --ignore=.env.example \
  --ignore=../.env \
  --ignore=../.env.example \
  tests/test_india*.py \
  tests/test_live_orchestrator_runner.py \
  tests/test_run_manifest.py
```

If the discovery command returns no files, do not run the wildcard command. Verify that the current
directory is exactly the application directory shown above. As a shell-independent alternative,
pass the discovered paths with `find`/`xargs`:

```bash
find tests -maxdepth 1 -type f -name 'test_india*.py' -print0 \
  | xargs -0 python -m pytest -q \
      --ignore=.env \
      --ignore=.env.example \
      --ignore=../.env \
      --ignore=../.env.example \
      tests/test_live_orchestrator_runner.py \
      tests/test_run_manifest.py
```

Live-provider and production-write commands must follow the operations runbook, respect provider
quota, and be executed only after the two P0 ingestion defects are fixed.

## 11. Final acceptance checklist

- [ ] Corporate-action persistence is idempotent.
- [ ] `historical_stats` completes without HTTP 422.
- [ ] Required IndianAPI capabilities are mapped to report consumers.
- [ ] Statements and transcripts are included where analytically required.
- [ ] Production ingestion run finishes successfully.
- [ ] Required normalized tables contain expected current data.
- [ ] Provider usage, watermarks, raw lineage, and run status are recorded.
- [ ] Fundamental price features read from `PriceRepository`.
- [ ] Ownership has one normalized source of truth.
- [ ] Regime and sentiment fallbacks are explicit and manifested.
- [ ] UI and PDF charts read from the canonical price store.
- [ ] Screener UI uses the canonical materialized API.
- [ ] Screener totals match displayable result rows.
- [ ] Active/inactive symbol classification is correct.
- [ ] Company names are shown for the active priced universe and report selector.
- [ ] Explicit 5Y graph control works.
- [ ] History coverage distinguishes 5Y-complete, since-listing, incomplete, and unavailable.
- [ ] A real India report succeeds through `main.py` and `/api/report`.
- [ ] UI report values reconcile to normalized repository records.
- [ ] Generated PDF uses the same evidence and price sources as the UI report.
- [ ] A post-implementation run manifest proves the final data path and as-of state.

## 12. Final status statement

The India ingestion layer has substantial architecture, storage, parsing, adapter, API, screener,
and operations code in place. The focused integration tests are encouraging. However, the system is
currently **partially integrated rather than fully production-verified** because live ingestion is
failing, several consumers still bypass the canonical repository, data/name/history coverage is not
complete for the declared universe, and no successful post-implementation report proves the entire
`main.py` → backend → workflow → UI/PDF chain.
