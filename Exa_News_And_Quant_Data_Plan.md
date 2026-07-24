# Exa Usage, News Collection, and Quantitative Data Sourcing Plan

**Date:** 2026-07-22
**Scope:** Follows Phases 0–3 of `Factor_Coverage_And_Web_Search_Proposal.md`
**Status:** Proposal for review — no implementation started

---

## 1. Verdict first

**1. The Exa integration is disciplined but thin.** The client enforces strict published dates, domain allowlists, and entity post-filtering — all correct. But retrieval is one generic query per ticker (`"{symbol} stock earnings guidance filing company news"`), matched against the bare symbol plus an 18-entry static alias dict. For India this is a recall disaster: most Indian financial news says "Tata Motors", not "TATAMOTORS", so paid results are fetched and then discarded by the entity filter.

**2. The biggest sentiment win is not more Exa calls — it is name-based retrieval plus a persistent news store.** Query by company name, push entity matching server-side with `includeText`, split one kitchen-sink query into event-class queries, and stop re-buying the same articles every scan by persisting signals with a fetch watermark.

**3. Exa should exit the quantitative path entirely.** Structured connectors (EDGAR, NSE — built in Phase 2) are the primary ownership path; `ExaFilingLocator` becomes a manual fallback only. India runtime fundamentals come from yfinance first and a screener.in extraction module second. Exa's only production role becomes narrative/news.

**4. Cost is controllable and measurable.** Every Exa response now returns `costDollars.total`. A budget governor plus watermark-incremental fetching turns an open-ended spend into a capped, observable one.

---

## 2. Current Exa usage — audit

| Module | Class / function | Purpose | Verdict |
|---|---|---|---|
| `data/web_search/exa.py` | `ExaSearchClient.search()` | Single `/search` call; strict date window, domain allowlist, in-memory 300s cache, `type: "auto"`, text+highlights contents | Keep; extend |
| `xmaf/connectors/feeders/exa.py` | `ExaNewsFeeder._fetch()` | One query per ticker, `category="news"`, ≤20 results, entity post-filter via `ticker_is_mentioned` | Redesign |
| `data/ownership/discovery.py` | `ExaFilingLocator.locate()` | Domain-bounded filing discovery, `category="financial report"`, text discarded | Demote to fallback |
| `data/ownership/cli.py` | `locate` command | CLI wrapper over the locator | Keep as manual tool |

**What is already right** (do not lose in the redesign): publication dates are never invented — results without `publishedDate` are dropped; domain allowlists are re-verified client-side, not trusted from the API; search text never becomes a factor value; enablement is opt-in via key presence with an explicit kill switch (`INVESTMENT_RESEARCH_ENABLE_EXA`).

**Six weaknesses, ranked:**

1. **Symbol-only recall (India-fatal).** Query and entity filter both use the bare symbol. `TICKER_ALIASES` covers 18 names by hand. Nifty 500 coverage requires name resolution from data, not a hand-typed dict.
2. **One generic query.** A neural search engine rewards specific, semantically rich queries. "stock earnings guidance filing company news" is a keyword soup that retrieves the middle of the distribution — it never deliberately looks for pledge news, order wins, regulatory actions, or auditor resignations.
3. **Paid-then-discarded results.** Entity filtering happens after Exa returns (and bills) content. Exa's `includeText` (one phrase, ≤5 words) can enforce the company name server-side.
4. **No persistence.** The 300-second in-memory cache means every scan re-fetches the same articles. There is no accumulated news history, so sentiment can never be backtested and repeat spend is unbounded.
5. **No budget accounting.** `costDollars.total` is returned on every response and currently ignored.
6. **No spam control.** No `excludeDomains` for PR-wire churn, no `userLocation: "IN"` for Indian tickers, and credibility is binary (official vs 0.70-everything-else).

**API surface check (verified against current Exa docs, July 2026):** `livecrawl` is deprecated in favor of `contents.maxAgeHours`; `numSentences`/`highlightsPerUrl` are deprecated (the client's `highlights: {maxCharacters}` object form remains valid); categories are `company`, `people`, `publication`, `news`, `personal site`, `financial report`; `news` and `financial report` support date and domain filters, but `company`/`people` do **not** — never combine those categories with date filters. Since March 2026, contents for the first 10 results are bundled into the $7/1k search price, with a $1/1k surcharge per result past the tenth — **keep `numResults ≤ 10`** unless there is a reason to pay the surcharge.

---

## 3. Division of labor — target state

| Data | Primary source | Secondary | Exa's role |
|---|---|---|---|
| News / narrative (US) | Alpaca, yfinance feeders | **Exa news feeder** | Gap-filler, higher-recall retrieval |
| News / narrative (India) | **Exa news feeder** | yfinance (thin for NSE) | Primary — this is the confirmed India hole |
| US fundamentals | Existing ingestion (unchanged) | — | None |
| India fundamentals (runtime) | **yfinance** | **screener.in module** | None |
| India fundamentals (training panel) | NSE/BSE bhavcopy + PIT pipeline (Phase 4) | — | None |
| Ownership US | EDGAR via `edgartools` (Phase 2, built) | — | None |
| Ownership India | NSE connectors (Phase 2, built) | screener.in shareholding snapshot | `ExaFilingLocator` as manual fallback only |
| Filing documents | Structured connectors | — | Fallback locator, never scheduled |

---

## 4. News collection redesign (sentiment lane)

### 4.1 N1 — Company-name alias store

Replace the static `TICKER_ALIASES` dict with a generated alias table.

- **Sources:** India membership store `company_name` (already built by `build_india_membership_store.py`), US metadata `longName`/`shortName` (already collected in `datasetBuilder` metadata).
- **Normalization:** lowercase; strip `Ltd`, `Limited`, `Pvt`, `&` variants; emit both full name and distinctive short form ("Tata Consultancy Services" → also "tata consultancy"). Skip aliases that are common English words to avoid false positives.
- **Placement:** `xmaf/connectors/aliases.py` with a build script; `ticker_is_mentioned` gains an optional alias-lookup parameter, keeping the static dict as fallback so nothing breaks without the store.

### 4.2 N2 — Event-class query pack

Replace the single query with a small pack of semantically specific queries per ticker. Exa is a neural engine; each query should read like the article you want to find.

| Class | Query template (with company name, not symbol) | Cadence |
|---|---|---|
| Core | `"{name} quarterly results earnings report"` | Every scan |
| Guidance / management | `"{name} management guidance outlook CEO commentary"` | Rotating |
| Orders / deals | `"{name} order win contract acquisition partnership"` | Rotating |
| Regulatory / legal | `"{name} regulatory investigation penalty litigation"` | Rotating |
| Analyst action | `"{name} analyst rating target price upgrade downgrade"` | Rotating |
| India-specific | `"{name} promoter pledge stake sale bulk deal"` | Rotating (India only) |

- **Per scan: core query + one rotating class** (round-robin keyed on ticker+date), so cost stays ~2 searches per ticker per scan, while all classes get coverage across a week.
- **`includeText: ["{name}"]`** — server-side entity enforcement. Constraint: one phrase, max 5 words; truncate long names to their distinctive prefix.
- **`userLocation: "IN"`** for `.NS`/`.BO` tickers.
- **`excludeDomains`** blocklist for PR-wire and content-farm domains (start small, grow from observed discards).
- Keep `category="news"`, `numResults ≤ 10`, strict date window from the watermark (§4.3).

### 4.3 N3 — Persistent news store (the big cost and capability lever)

New package mirroring the existing store patterns (`SnapshotStore`, `OwnershipStore`):

```text
data/news/
├── schemas.py     NewsArticle: url_hash (pk), ticker, source_name, domain, title,
│                  body, highlights, published_at, first_seen_at, credibility,
│                  query_class, cost_dollars, raw_json
└── store.py       NewsStore — SQLite, insert-or-ignore on url_hash × ticker
```

- **Fetch watermark:** per ticker, `start_published_date = max(published_at) in store` (floor: `now − lookback_days`). Repeat scans only pay for the gap since the last scan instead of re-buying the full window.
- **Feeder becomes read-through:** `ExaNewsFeeder._fetch()` = incremental Exa fetch → upsert into store → return signals from store for the full requested window. The aggregator contract (`IngestedSignal`) is unchanged; dedup in the aggregator stays as a second line of defense.
- **PIT discipline:** record `first_seen_at` (ingestion time) alongside `published_at`. Availability for any future sentiment backtest keys on `first_seen_at` — same `as_of` vs `filing_date` principle as §7.1 of the factor proposal. This is what turns runtime news into an accumulating, backtestable history.

### 4.4 N4 — `ExaSearchClient` extensions

Additive, backward-compatible parameters: `include_text`, `exclude_domains`, `user_location`; surface `costDollars.total` on results (add `cost_dollars` to `ExaResult` or return alongside). Keep `type: "auto"`, strict-date validation, and client-side domain re-verification exactly as-is. Contents stay text (≤4,000 chars, FinBERT needs body text) + highlights.

### 4.5 N5 — Budget governor

- Log every call's `costDollars` into a `news_fetch_log` table (ts, ticker, query_class, num_results, accepted, cost).
- `EXA_DAILY_BUDGET_USD` env var; once exceeded, the feeder reports unavailable with reason `"EXA daily budget exhausted"` — the existing `unavailable_reason()` machinery already handles graceful degradation.
- **KPI: cost per accepted signal** and discard rate per query class. This is the number that tells you whether §4.2 queries are pulling their weight, and which classes to retire.

### 4.6 N6 — Market-pulse feeder (deferred)

Market-level queries ("Nifty 500 earnings surprises this week") with alias-based multi-ticker resolution could add breadth cheaply, but entity resolution risk is higher. Revisit after N1–N5 land and the discard-rate KPI exists.

---

## 5. Quantitative path — making Exa smaller

### 5.1 yfinance — primary India runtime fundamentals

`check_india_yfinance_coverage.py` already probes prices, metadata, and statement tables for the Nifty 500. Use its results to gate rollout. Known caveat (documented in `datasetBuilder.py` India notes): `ticker.financials` for NSE stocks is TTM-flavored and has no filing dates — **runtime deterministic score only, never the training panel.** The training-panel path remains bhavcopy + PIT pipeline (Phase 4).

### 5.2 screener.in extraction module

```text
data/fundamental/india/screener.py   ScreenerFetcher — per-company extraction
```

- **What it supplies:** quarterly results, key ratios (several absent from yfinance for NSE names), cash flow, and the shareholding-pattern snapshot (promoter %, pledge %, FII, DII, public) — a useful stopgap and cross-check while the NSE ownership connectors mature.
- **Grade: medium-low reliability, runtime-only.** Undocumented endpoints/HTML, can change without notice; current-listing only, so the §9 survivorship rule from the factor proposal applies in full — nothing from screener.in enters a historical panel.
- **Conduct:** ≥2s between requests, daily on-disk cache keyed by symbol×date, explicit `User-Agent`, and stop if the site objects. Screener.in Pro's CSV export is the legitimate upgrade path if this becomes load-bearing.
- **Cross-validation:** where yfinance and screener.in overlap (ROE, D/E, market cap), log disagreements >10% — a free data-quality tripwire for both sources.

### 5.3 `ExaFilingLocator` demotion

Keep the class and CLI for ad-hoc manual discovery; remove it from any scheduled or automated path. Structured connectors are the only automated ownership source. Net effect: scheduled Exa spend = news feeder only.

---

## 6. Cost model (approximate, at $7/1k searches, contents bundled ≤10 results)

| Scenario | Searches/day | Cost/day | Cost/month |
|---|---|---|---|
| Naive: 600 tickers × 1 query, no store | 600 | $4.20 | ~$126 |
| Naive: 600 tickers × 2 queries | 1,200 | $8.40 | ~$252 |
| **Proposed:** active-watchlist scan (50 tickers × 2 queries) + watermark | ~100 | ~$0.70 | ~$21 |
| **Proposed** + weekly full-universe sweep (600 × 1) | +600/wk | +$4.20/wk | ~$39 total |

The store watermark is what makes the sweep cheap to repeat; the query pack is what makes each dollar retrieve something the sentiment cascade can use. Free-tier credits (~$10/month currently) roughly cover the active-watchlist mode alone.

---

## 7. Sequence

Runtime lane throughout — nothing here touches the training panel or requires retraining.

**Stage A — Client + aliases** (small): §4.4 client params, §4.1 alias store, wire aliases into `ticker_is_mentioned`.
*Accept:* India ticker query by company name returns >0 entity-matched results for ≥80% of a 30-ticker sample.

**Stage B — News store + feeder redesign:** §4.3 store, §4.2 query pack, feeder rewrite as read-through, `first_seen_at` recorded.
*Accept:* second scan of the same ticker/day issues 0 new paid searches; India tickers with ≥1 sentiment signal goes from ~0% to a measured baseline.

**Stage C — Quant modules:** §5.2 `ScreenerFetcher`, yfinance runtime join, cross-validation tripwire, locator demotion.
*Accept:* deterministic score for a sample of Nifty 500 names computes from yfinance+screener without any Exa call.

**Stage D — Budget + observability:** §4.5 governor, fetch log, cost-per-accepted-signal and discard-rate reporting per query class.
*Accept:* a scan with `EXA_DAILY_BUDGET_USD=0.10` degrades gracefully and reports the reason.

---

## 8. Risks and open questions

- **`includeText` limits:** one phrase, ≤5 words; multi-item arrays 400. Long company names must truncate to a distinctive prefix; verify truncation doesn't over-filter.
- **Alias false positives:** symbols/short names that are words ("LT", "ITC"). Mitigation: word-boundary matching (already in `ticker_is_mentioned`) plus require `contains_financial_keywords` for low-distinctiveness aliases.
- **`publishedDate` is estimated by Exa.** The client's hard date-window re-check stays mandatory; the store's `first_seen_at` is the trustworthy timestamp for PIT purposes.
- **Pricing drift:** Exa repriced in March 2026; re-verify the bundled-contents rule and per-search rate on the dashboard before relying on §6 numbers.
- **screener.in fragility and terms:** undocumented, may block scraping; treat as disposable and keep yfinance the primary. Do not let anything load-bearing depend on it.
- **Duplicate dedup layers** (store `url_hash` + aggregator content dedup) are redundant by design — cheap insurance, not a bug.

---

## 9. Sources

- [Exa Search API reference (current parameters, deprecations, categories)](https://exa.ai/docs/reference/search-api-guide-for-coding-agents)
- [Exa pricing explained — March 2026 bundling and surcharges](https://fastcrw.com/blog/exa-pricing-explained)
- [Exa pricing overview](https://shipsquad.ai/pricing/exa-ai)
- [screener-scraper-pro — community screener.in extractor](https://github.com/VishwaGauravIn/screener-scraper-pro)
- [Screener.in scraper (Apify) — endpoint shape reference](https://apify.com/shashwattrivedi/screener-in/api)
- Codebase: `data/web_search/exa.py`, `xmaf/connectors/feeders/exa.py`, `data/ownership/discovery.py`, `xmaf/connectors/schemas.py`, `xmaf/connectors/aggregator.py`, `data/fundamental/check_india_yfinance_coverage.py`, `data/fundamental/datasetBuilder.py` (India notes)
