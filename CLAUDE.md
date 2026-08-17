# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

`README.md` is the maintained handbook (features, CLI flags, env vars, API routes, operations
runbooks). This file covers what is not obvious from reading a single file.

## Environment and commands

There is **no virtualenv in this checkout**. The README's `../venv/bin/python` prefix assumes one at
`../venv`; create it before running anything:

```bash
python3 -m venv ../venv
../venv/bin/python -m pip install -e ".[api,dev]"
# optional integrations
../venv/bin/python -m pip install -e ".[api,dev,sentiment-providers,sentiment-ml,screener-xlsx,langgraph]"
brew install libomp     # XGBoost cannot load without it on macOS
```

```bash
# Full suite. pyproject sets pytest pythonpath = ["src", "."], so PYTHONPATH is not required here.
PYTHONDONTWRITEBYTECODE=1 ../venv/bin/python -m pytest tests -q

# One file / one test. Most test files are unittest.TestCase classes; a minority are bare
# pytest functions. Both run under pytest.
../venv/bin/python -m pytest tests/test_phase8_long_term_analysis.py -q
../venv/bin/python -m pytest tests/test_india_store.py::WatermarkStateTests::test_name -q

# CLI (needs PYTHONPATH=src unless the package is pip-installed)
PYTHONPATH=src ../venv/bin/python -m investment_research --market INDIA --tickers TCS.NS --enable-phase8-analysis
PYTHONPATH=src ../venv/bin/python -m investment_research --help

# Local FastAPI + browser UI on 127.0.0.1:8000 (docs at /docs)
../venv/bin/python main.py

# Alembic (India canonical store); alembic.ini prepends src/ to sys.path
../venv/bin/python -m alembic upgrade head
```

`ruff` is configured check-only (`select = ["F"]`, F401 enforced, F841 still ignored); there is
no formatter, deliberately. The 11
console scripts (`investment-research`, `investment-research-india-data`, …) are declared in
`pyproject.toml` and only exist after an editable install. Operator tools are invoked by **script
name**, not by `python -m` — the module paths behind them are internal.

**13 tests fail in a fresh checkout and always have.** They need model artifacts, a populated
`runtime/cache/india_ingestion.sqlite`, and `pit_membership.parquet`, none of which are committed.
See `docs/ARCHITECTURE_MIGRATION_STATUS.md` §1 before treating a failure as a regression.

## Architecture

`docs/ARCHITECTURE.md` is the living description; `docs/ARCHITECTURE_MIGRATION_STATUS.md` records
what is done, what is open, and every decision that was escalated rather than made.

### Boundaries are drawn by allowed side effects, not by subject

Nine layers, each permitted to import only downward:

```text
research/      offline ML lifecycle; nothing below may import it
interfaces/    cli · http
pipeline/      state · graph · nodes · assembly · runner · manifest · replay
reporting/     view models · renderers                [no I/O of any kind]
scoring/       combiner · rules · confidence · labels  [contracts + platform only]
analysis/      fundamental · regime · sentiment · ownership · valuation
data/          store · acquisition · ingestion · projection · reference
contracts/     every cross-boundary type + factor formulas + version constants  [no I/O]
platform/      paths · env · settings · time · serialization   [stdlib only]
```

This is enforced, not documented: `tests/test_architecture_boundaries.py` parses every module and
compares against a recorded inventory. A *new* violation fails; a *fixed* one fails too, so the
inventory shrinks deliberately. Regenerate it with
`python -m tests.test_architecture_boundaries --record` and review the diff.

`scoring/` and `research/` are hard-enforced with no grandfathered entries. `contracts/`,
`reporting/`, and `data/reference/` may import no I/O library at all. Every recorded violation that
remains carries a written reason in `VIOLATION_REASONS`; adding one without a reason fails the
build, and so does leaving a reason behind for an edge that was fixed.

### One convergence point

CLI, FastAPI, and library callers all funnel into `pipeline/runner.py::run_live_pipeline()`. That
function owns *sequence*; the modules in `pipeline/assembly/` own the work:

| Module | Owns |
|---|---|
| `assembly/config.py` | `RunRequest` (what the caller asked) and `ResolvedRun` (what the run will do) |
| `assembly/inputs.py` | Snapshots, regime data, the India preflight |
| `assembly/model_features.py` | Panel resolution **and** the model-safety gate |
| `assembly/ownership.py` | The point-in-time overlay (read only) |
| `assembly/evidence.py` | Report evidence and the news store, so `reporting/` needs neither |
| `assembly/artifacts.py` | Report, PDF, run id |

**Adding a data source means adding an assembly module or extending one, not editing a node.**
`run_live_pipeline`'s signature is a public contract pinned parameter-by-parameter in
`tests/test_pipeline_public_surface.py`.

### Six-node sequential graph

`pipeline/graph.py` wires `fundamental → ingestion → regime → sentiment → combiner → report`.
LangGraph is an **optional extra**; `_SimpleCompiledGraph` is a local fallback with identical node
order, and `tests/test_graph_backend_equivalence.py` asserts both backends execute the same
sequence. Nodes in `pipeline/nodes/` are thin wrappers that isolate failures per ticker; the real
logic lives in `analysis/` and `scoring/`.

`StockOrchestratorState` (`pipeline/state.py`) is a `TypedDict(total=False)` and is the only
contract between nodes. It carries both live inputs and `precomputed_*` / `replay_*` fields —
replay works by prefilling those instead of branching node logic.

### India data flows through a projection seam

The canonical India store (SQLAlchemy models + Alembic under `data/store/`, default
`runtime/cache/india_ingestion.sqlite`) is **not** read by the analytical engines.
`data/projection/india/*.py` project canonical rows into the same `FundamentalSnapshot` /
price-frame / evidence contracts the US path uses (`contracts/fundamentals.py`). Keep
market-specific normalisation in projection so the engines stay market-neutral.

Ownership is not a graph node: `run_live_pipeline()` builds a point-in-time overlay before the
graph runs, and the combiner/report consume it. Ownership *refresh* — the one call that writes
through a provider — lives in `data/ingestion/ownership_refresh.py`.

### Sentiment lives under `analysis/sentiment/`

`data/acquisition/feeds/aggregator.py` normalises sources into `IngestedSignal`; the cascade is
Tier 0 deterministic triage → optional FinBERT Tier 1 → optional local LLM Tier 2 → fusion. Heavy
ML deps are optional extras; a missing model must record a fallback and stay neutral, never trigger
a download. `research/backtesting/` is real, tested code that the graph does not call; it is
reserved for the future backtest harness (N16 — unused is not dead).

### Research is one-way

Nothing outside `research/` imports it. The training stack — dataset builders, walk-forward
harnesses, panel preparation — is **not** in any runtime import closure, and that is measured by
execution in `tests/test_import_closure.py`, not merely by static rule.

The inference half that runtime genuinely needs was extracted into `analysis/fundamental/`:
`inference.py` (model load, feature validation, prediction, cross-sectional transform),
`ensemble.py`, `price_features.py`, and `artifact_promotion.py` (verifying a bundle's promotion
evidence). **Research imports these back rather than keeping copies** — a transform that differed
between training and inference would silently corrupt every score, and no training test would
notice.

One deferred exception exists and is enumerated in the boundary test's allow-list.

### Reserved, not implemented

`analysis/{chart,macro,risk,portfolio}/` are placeholder packages.
`docs/MVP_Full_Architecture_Plan.md` and `docs/US_Track_And_Chart_Agent_Guide.md` describe future
work, not runtime behavior.

## Invariants that constrain almost every change

These are enforced by tests and are the usual reason a change breaks something far away:

- **Cache-first.** CLI/API/library runs do not refresh providers unless explicitly asked. Provider
  calls, paid searches, and model downloads are opt-in and budgeted; scheduled jobs own refresh.
- **Point-in-time.** Economic period end, public availability/filing date, membership period, sector
  availability, and price as-of date are distinct fields. A historical `--as-of-date` disables live
  refresh; every decision-date lookup applies `filing_date <= decision_date`.
  `platform/time.py::known_by_datetime` is where "what may this decision see" is decided.
- **Fail closed.** Missing evidence stays unavailable — never coerced to zero, never backfilled with
  current data. Unsafe model artifacts, unstable FCF, financial-sector industrial DCF/ROIC, and thin
  peer groups are withheld with a reason.
- **Presentation ≠ scoring.** Phase 6–8 output (`--enable-capital-returns`, `--enable-valuation`,
  `--enable-phase8-analysis`) is display-only. This is now structural: those engines live in
  `analysis/`, and `scoring/` may import only `contracts/` and `platform/`, so scoring cannot reach
  them. `tests/test_report_golden.py` still asserts the digest is unchanged.
- **Reporting performs no I/O.** No database read, no provider construction, no network. If a report
  needs evidence, `pipeline/assembly/evidence.py` loads it and passes it in.
- **Replay determinism.** Manifests capture scoring inputs, component hashes, evidence digests, and
  policy versions; replay must verify the expected digest with zero provider calls.
- **One typed view.** Retail, analyst, API, and PDF all render from `contracts/reporting.py` +
  `reporting/retail_view.py`. Audience changes detail, never the score.
- **Version bumps.** A semantic change to scoring/confidence/label policy or to a serialized view
  requires bumping its version constant in `contracts/versions.py` and regenerating
  promotion/replay evidence. All 17 constants are pinned in `tests/test_contract_versions.py`; a
  structural move must never bump one.
- **Imports.** Only `investment_research.*`. The pre-migration paths (`orchestration/`, `agents/`,
  `xmaf/`, `models/`, `config/`, `data/fundamental/`) no longer exist; do not reintroduce them, and
  do not reintroduce `ai_stock_research` or `ai_stock_orchestrator` from older sibling trees.

## Model safety gate

`config/model_safety.json` is a separate policy from the LambdaMART feature-column contract. US
artifacts are **quarantined** (PIT metadata leakage + unverified survivorship), India is
**conditional** with a 120-day panel freshness ceiling and required lineage columns. Runtime
enforcement is `analysis/model_integrity.py` (`assess_runtime_model_frame`), called from
`pipeline/assembly/model_features.py`. Artifact promotion evidence is verified by
`analysis/fundamental/artifact_promotion.py` every time a bundle is loaded. Training successfully
does not promote a model: promotion needs a panel audit, historical/live feature parity
(`research/panels/parity_harness.py`), and walk-forward evidence. Deterministic scores remain the
fallback whenever the gate fails.

## Paths and configuration

`platform/paths.py` resolves every root from `INVESTMENT_RESEARCH_ROOT` or the installed source
location — **never the shell working directory**. Tests cover arbitrary-cwd execution, so use the
`paths.py` constants rather than relative paths. `platform/environment.py::load_project_environment()`
loads `.env` without overriding already-exported variables and is called by executable entry points
only; library callers manage `os.environ` themselves. Deployment paths (databases, report
directories, model artifact bundles) live in `platform/settings/`.

`platform/native_runtime.py` caps OpenMP/BLAS threads at 1 by default before scientific imports (a
second LambdaMART model load aborted the process on macOS otherwise). API reports run in spawned
worker processes for the same reason.

Git-ignored and never committed: `.env`, `runtime/cache|logs|reports|backups|checkpoints`,
`data/datasets/**`, `artifacts/**` (only `.gitkeep`/README files are tracked).
`runtime/decision_history.sqlite` **is** tracked deliberately — it holds the published-label
hysteresis state that makes the committed manifests' labels reproducible. It goes dirty after a live
run; that is expected, and the reasoning is in `docs/ARCHITECTURE_MIGRATION_STATUS.md` §5.

## Testing conventions

Tests are grouped by behavior, not by source file. Deterministic fixtures live in `tests/fixtures/`
with builders in `tests/report_golden_fixture.py` and `tests/sentiment_fixtures.py`. There is no
`conftest.py`. `tests/release/` holds acceptance validators that produce dated release evidence;
they are named `validate_*` so the default suite does not collect them.

**Never regenerate `golden_india_long_term_view.json`, `phase0_baseline.json`, or
`replay_corpus_baseline.json` to make a diff pass.** If one changes, the change is wrong.

When changing scoring, data, models, or reports: add both a success-path and an
unavailable/fail-closed test; run the focused phase tests plus the full suite; update golden
fixtures deliberately, never to make a diff pass. PDF changes need render inspection in addition to
text assertions. Live-provider tests must be explicit opt-ins (e.g.
`scripts/fmp_smoke_check.py --live`).

**When moving a module, check for string `patch()` targets.** A stale
`patch("investment_research.old.path.name")` silently patches nothing while the test keeps passing.
Seven were found and fixed during the restructure; the technique is to patch where the name is
*resolved*, not where it is re-exported.

## Release status caveat

Technical completion is not launch approval. `docs/long_term_report_release_policy.md` is
authoritative for permitted claims; public marketing is not yet authorised. Keep user-facing wording
non-actionable (neutral score bands, not BUY/HOLD/AVOID) and retain the research-only,
non-personalised-advice disclosure.
