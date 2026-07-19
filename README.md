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

## Test

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. \
  ../venv/bin/python -m unittest discover -s tests -p 'test_*.py'
```

X-MAF tests are under `tests/xmaf/`. Heavy ML dependencies are optional; the
current sentiment engine retains its deterministic fallbacks when they are not
installed.

## Development rule

Import only from `investment_research.*`. Do not add new imports from
`ai_stock_research`, `ai_stock_orchestrator`, or the old top-level `src`
package. This keeps this directory independently movable and testable.
