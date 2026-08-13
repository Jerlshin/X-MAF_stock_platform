# India Data Ingestion Operations Runbook

**Applies to:** the local SQLite deployment described by
`India_Data_Ingestion_Layer_Implementation_Plan.md`.

## Safety rules

- Run all commands from the `investment_research_system` project root with `PYTHONPATH=src`.
- Keep one ingestion writer. API workers and reports are read-only consumers of the normalized store.
- Never put the IndianAPI key on a command line or in output. The project environment loader supplies it.
- Historical `as_of` and replay runs are cache-only. A current live run is the only path allowed to construct a provider client.
- `post-close` imports official NSE data before refreshing provider evidence. Do not set the provisional-bar semantic switch until the live P0 close/LTP check is signed off.
- India regime runs read only the normalized store. Missing NIFTY/VIX or RBI data remains explicitly missing/UNKNOWN; the runtime does not fall through to Yahoo, FRED, or US rates.

## Regime data sources

The coordinator refreshes official NSE daily all-index files for completed NIFTY 50 and INDIA VIX
sessions. IndianAPI `/indices` is retained as an intraday snapshot, not as historical OHLC. The
initial newest-first bootstrap is bounded by `INDIA_NSE_INDEX_BACKFILL_DAYS` (default `520`) and
`INDIA_NSE_INDEX_MAX_CALLS_PER_RUN` (default `260`). Re-runs request only missing weekdays and use
stored watermarks for holidays/unpublished files.

RBI discovery is anchored to the hardcoded official portal
`https://data.rbi.org.in/DBIE/` and the path `Statistics → Financial Sector → Key Rates`. The portal
HTML is never parsed as observations: Exa results are accepted only when they resolve to a direct
`data.rbi.org.in` CSV/XLS/XLSX or an explicit download/export endpoint.

If a stable direct export URL is identified, pin it to bypass discovery:

```text
INDIA_RBI_MACRO_URL=https://<official-rbi-host>/<pinned-export>
INDIA_RBI_MACRO_REFRESH_HOURS=24
```

Only HTTPS `rbi.org.in` hosts are accepted. If the pinned URL is absent and Exa is enabled, one
domain-bounded Exa result may discover the source URL; search-result text is discarded and never
used as factor data. The downloaded RBI export must contain a date, policy repo rate, and—if the
macro-growth classifier is required—exact 2-year and 10-year Government-security yield columns.

Refresh and validate only the market-wide regime resources:

```bash
PYTHONPATH=src ../venv/bin/python -m investment_research.data.ingestion.scheduler regime-refresh
PYTHONPATH=src ../venv/bin/python -m investment_research.data.ingestion.scheduler status --limit 50
```

## Bootstrap and migrations

Inspect or resume the checkpointed five-year official-data pipeline:

```bash
PYTHONPATH=src investment-research-india-data --status
PYTHONPATH=src investment-research-india-data --lookback-years 5
```

The pipeline applies Alembic migrations, validates every stage, imports committed batches, and is idempotent. A failed stage is resumed from its checkpoint. Use `--restart-stage` only after correcting that stage's inputs.

Provider status without a live call:

```bash
PYTHONPATH=src investment-research-india-provider status
PYTHONPATH=src investment-research-india-ops status
```

## Scheduled jobs

Refresh and validate the Nifty 500 fundamental peer cache before enabling external reports. The
default command is cache-only and exits non-zero until the coverage gates pass:

```bash
PYTHONPATH=src investment-research-india-ops peer-refresh
```

After configuring the provider key and a finite request budget, explicitly acknowledge the live
fundamental backfill. The command refreshes the supported Nifty 500 universe, materializes the
legacy `FundamentalSnapshot` cache used by scoring, and emits sector/snapshot/freshness/peer-quality
gates. This peer-cache workflow uses one core company call per stale ticker; it does not invoke the
optional historical/forecast endpoints. Re-runs use endpoint watermarks and are idempotent. If the
budget is exhausted, completed records are materialized before exit and the JSON result reports
`planned_provider_calls`, `remaining_provider_calls`, and `checkpointed` for the next run.

```bash
PYTHONPATH=src investment-research-india-ops peer-refresh --execute-live
```

Refresh an explicit screener/watchlist batch during market hours:

```bash
PYTHONPATH=src investment-research-india-ops intraday \
  --symbol RELIANCE --symbol TCS --symbol INFY
```

Refreshing every active symbol requires the deliberate `--all-symbols` flag. Set a finite `INDIAN_API_DAILY_REQUEST_BUDGET` before enabling it in a scheduler.

After market close, import the official session first and then refresh quotes, evidence, completed
index history, RBI macro data, and movers:

```bash
PYTHONPATH=src investment-research-india-ops post-close \
  --session-date 2026-08-11 --symbol RELIANCE --symbol TCS
```

The command returns non-zero when the official file is unavailable or a required cached resource is empty. Re-running the same session is safe. `--skip-official` is an operator override for provider-only diagnostics, not the normal daily path.

## Backup and restore

Take a consistent online SQLite backup:

```bash
PYTHONPATH=src investment-research-india-ops backup \
  --destination runtime/backups/india_ingestion.sqlite
```

Restore only after stopping the ingestion writer and API processes that hold the database. The explicit `--force` flag acknowledges that the target database will be replaced:

```bash
PYTHONPATH=src investment-research-india-ops restore \
  --source runtime/backups/india_ingestion.sqlite --force
```

After restore, run `investment-research-india-ops status` and a cache-only screener/report smoke test before restarting schedules.

After upgrading a database created before revision `20260811_0003`, preview and then apply the one-time legacy source-quality repair:

```bash
PYTHONPATH=src investment-research-india-ops repair-price-quality --dry-run
PYTHONPATH=src investment-research-india-ops repair-price-quality
```

## Raw-payload retention

Preview first:

```bash
PYTHONPATH=src investment-research-india-ops retention --dry-run
```

Then enforce the configured TTL:

```bash
PYTHONPATH=src investment-research-india-ops retention
```

Deletion is restricted to files whose normalized paths are below the configured India raw-payload root and whose lineage rows are older than the cutoff.

## Monitoring and incident response

Monitor `/api/india/ingestion/status`, `/api/india/ingestion/budget`, and `/api/screener/metadata`.
The ingestion status response includes separate recent-fetch lists for `indianapi`, `nse_indices`,
`rbi_dbie`, and `exa`. Alert on:

- three consecutive endpoint failures or an active cooldown;
- quota remaining below the planned post-close reserve;
- screener snapshots whose `stale` field is true;
- parser warnings, quarantined bars, or incomplete coverage;
- a held writer lease older than its TTL;
- backup failure or SQLite `integrity_check` other than `ok`.

On provider failure, leave the last snapshot available; the API recomputes staleness from the stored observation time. Do not bypass the provider cooldown. On a malformed response, preserve its `raw_payload_id`, add a sanitized fixture, repair the pure parser, and replay locally before another live request.

## Explicit acceptance gates

The following are operator-run because they consume quota or require external data:

1. Run the bounded P0 live acceptance probe before enabling provisional bars or an all-symbol schedule.
2. Record batch size, `/usage` delta, and intraday/post-close `close` versus `ltp` semantics.
3. Supply a licensed or exchange-derived point-in-time index-membership history before production historical-universe training. The current-constituent bootstrap remains smoke-test-only.

The acceptance probe is deliberately inert without its acknowledgement flag:

```bash
PYTHONPATH=src investment-research-india-provider acceptance \
  --execute-live --batch-symbol RELIANCE --batch-symbol TCS --batch-symbol INFY \
  --evidence-symbol RELIANCE
```

It records response shapes, raw-payload lineage IDs, quote `close`/`ltp` observations, and the provider usage delta in a sanitized report under `runtime/reports/`.
