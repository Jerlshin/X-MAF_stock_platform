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
../venv/bin/python -m pip install -e ".[api,dev,sentiment-providers,sentiment-ml,screener-xlsx]"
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

There is no linter or formatter configured. Console scripts (`investment-research`,
`investment-research-india-data`, `investment-research-ownership`, …) are declared in
`pyproject.toml` and only exist after an editable install.

## Architecture

### One convergence point

CLI (`cli.py`), FastAPI (`api.py`), and library callers all funnel into
`orchestration/live_runner.py::run_live_pipeline()`. That function — not the graph — owns cache and
provider assembly, the ownership overlay, model-feature resolution and safety gating, the typed
report view, PDF/Markdown artifacts, the run manifest, and run metrics. The graph only transforms
state. **Adding a data source or report artifact almost always means editing `live_runner.py`, not a
node.**

### Six-node sequential graph

`orchestration/graph.py` wires `fundamental → ingestion → regime → sentiment → combiner → report`.
LangGraph is used when importable; `_SimpleCompiledGraph` is a local fallback with identical node
order. Any change must keep both paths equivalent. Nodes in `orchestration/nodes/` are thin wrappers
(~70–160 lines) that isolate failures per ticker; the real logic lives in `agents/fundamental/`,
`orchestration/regime/`, `orchestration/combiner/`, and `xmaf/`.

`StockOrchestratorState` (`orchestration/state.py`) is a `TypedDict(total=False)` and is the only
contract between nodes. It carries both live inputs and `precomputed_*` / `replay_*` fields — replay
works by prefilling those instead of branching node logic.

### India data flows through an adapter seam

The canonical India store (SQLAlchemy models + Alembic under `data/store/`, default
`runtime/cache/india_ingestion.sqlite`) is **not** read by the agents. `data/adapters/india_*.py`
project canonical rows into the same `FundamentalSnapshot` / price-frame / evidence contracts the US
path uses (`data/fundamental/schemas.py`). Keep market-specific normalisation in the adapters so the
agents stay market-neutral.

Ownership is not a graph node: `run_live_pipeline()` builds a point-in-time overlay before the graph
runs, and the combiner/report consume it.

### Sentiment lives under `xmaf/`

`xmaf/connectors/aggregator.py` normalises sources into `IngestedSignal`; the cascade is Tier 0
deterministic triage → optional FinBERT Tier 1 → optional local LLM Tier 2 → fusion. Heavy ML deps
are optional extras; a missing model must record a fallback and stay neutral, never trigger a
download. `xmaf/computational_engines/{indicators,tft_gnn_model}.py` are **0-byte placeholders** —
there is no TFT/GNN implementation. `xmaf/backtesting/` is real, tested code that the graph does not
call; it is reserved for the future backtest harness.

### Reserved, not implemented

`agents/chart_analysis/`, `agents/macro/`, `agents/risk/`, `agents/portfolio/` are 2-line
placeholder `__init__.py` files. `docs/MVP_Full_Architecture_Plan.md` and
`docs/US_Track_And_Chart_Agent_Guide.md` describe future work, not runtime behavior.

## Invariants that constrain almost every change

These are enforced by tests and are the usual reason a change breaks something far away:

- **Cache-first.** CLI/API/library runs do not refresh providers unless explicitly asked. Provider
  calls, paid searches, and model downloads are opt-in and budgeted; scheduled jobs own refresh.
- **Point-in-time.** Economic period end, public availability/filing date, membership period, sector
  availability, and price as-of date are distinct fields. A historical `--as-of-date` disables live
  refresh; every decision-date lookup applies `filing_date <= decision_date`.
- **Fail closed.** Missing evidence stays unavailable — never coerced to zero, never backfilled with
  current data. Unsafe model artifacts, unstable FCF, financial-sector industrial DCF/ROIC, and thin
  peer groups are withheld with a reason.
- **Presentation ≠ scoring.** Phase 6–8 output (`--enable-capital-returns`, `--enable-valuation`,
  `--enable-phase8-analysis`) is display-only. Enabling it must not change the combined score,
  published label, or the canonical scoring digest — `tests/test_report_golden.py` asserts this.
- **Replay determinism.** Manifests capture scoring inputs, component hashes, evidence digests, and
  policy versions; replay must verify the expected digest with zero provider calls.
- **One typed view.** Retail, analyst, API, and PDF all render from `reports/view_models.py`.
  Audience changes detail, never the score.
- **Version bumps.** A semantic change to scoring/confidence/label policy or to a serialized view
  requires bumping its version constant and regenerating promotion/replay evidence:
  `orchestration/run_manifest.py:29-36` (manifest, `combiner-v3`, `fundamental-rank-v3`,
  `confidence-v2`, `label-stability-v1`) and `orchestration/reports/view_models.py:14-17`
  (`retail-view-v3`…`v6`).
- **Imports.** Only `investment_research.*`. Do not reintroduce `ai_stock_research` or
  `ai_stock_orchestrator` imports from older sibling trees.

## Model safety gate

`config/model_safety.json` is a separate policy from the LambdaMART feature-column contract. US
artifacts are **quarantined** (PIT metadata leakage + unverified survivorship), India is
**conditional** with a 120-day panel freshness ceiling and required lineage columns. Runtime
enforcement is `data/model_integrity.py` (`assess_runtime_model_frame`), called from
`live_runner.py`. Training successfully does not promote a model: promotion needs a panel audit,
historical/live feature parity (`agents/fundamental/lambdamart_parity_harness.py`), and walk-forward
evidence. Deterministic scores remain the fallback whenever the gate fails.

## Paths and configuration

`paths.py` resolves every root from `INVESTMENT_RESEARCH_ROOT` or the installed source location —
**never the shell working directory**. Tests cover arbitrary-cwd execution, so use the `paths.py`
constants rather than relative paths. `environment.py::load_project_environment()` loads `.env`
without overriding already-exported variables and is called by executable entry points only;
library callers manage `os.environ` themselves.

`native_runtime.py` caps OpenMP/BLAS threads at 1 by default before scientific imports (a second
LambdaMART model load aborted the process on macOS otherwise). API reports run in spawned worker
processes for the same reason.

Git-ignored and never committed: `.env`, `runtime/cache|logs|reports|backups`, `data/datasets/**`,
`artifacts/**` (only `.gitkeep`/README files are tracked).

## Testing conventions

Tests are grouped by behavior, not by source file. Deterministic fixtures live in `tests/fixtures/`
(golden view, phase acceptance evidence) with builders in `tests/report_golden_fixture.py` and
`tests/xmaf_fixtures.py`. There is no `conftest.py`.

When changing scoring, data, models, or reports: add both a success-path and an
unavailable/fail-closed test; run the focused phase tests plus the full suite; update golden
fixtures deliberately, never to make a diff pass. PDF changes need render inspection in addition to
text assertions. Live-provider tests must be explicit opt-ins (e.g.
`scripts/test_fmp_pipeline.py --live`).

## Release status caveat

Technical completion is not launch approval. `docs/long_term_report_release_policy.md` is
authoritative for permitted claims; public marketing is not yet authorised. Keep user-facing wording
non-actionable (neutral score bands, not BUY/HOLD/AVOID) and retain the research-only,
non-personalised-advice disclosure.
