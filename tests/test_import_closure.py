"""Guard the package's import-time modularity.

Python executes a parent package's ``__init__`` before any submodule, so a
single eager import at the package root removes the ability to load any layer
in isolation. Before this test existed, importing the 60-line ``paths`` module
pulled in 159 internal modules plus pandas, NumPy, XGBoost, SQLAlchemy, and the
sentiment stack.

Each closure is measured in a fresh subprocess, because once a module is
imported into the test process the measurement is meaningless.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

PACKAGE = "investment_research"

_PROBE = (
    "import sys, importlib; importlib.import_module({mod!r}); "
    "print(len([m for m in sys.modules if m == {pkg!r} or m.startswith({pkg!r} + '.')]))"
)

# (module, maximum internal modules its top-level import may pull in).
# Ceilings are set just above the measured value so an accidental eager import
# is caught, without failing on a legitimate one-module addition.
CLOSURE_CEILINGS = [
    (f"{PACKAGE}.platform.paths", 5),
    (f"{PACKAGE}.platform.settings.storage", 10),
    (f"{PACKAGE}.data.store.engine", 12),
    (f"{PACKAGE}.reporting.retail_view", 25),
]

# Entry points whose *runtime* closure must contain no training module. This is
# the by-execution half of the research boundary: the boundary test proves no
# module names research/, and this proves none loads it.
RESEARCH_FREE_ENTRY_POINTS = [
    f"{PACKAGE}.pipeline.runner",
    f"{PACKAGE}.interfaces.cli.report",
    f"{PACKAGE}.interfaces.http.app",
    f"{PACKAGE}.data.ingestion.india_pipeline",
]

_RESEARCH_PROBE = (
    "import sys, importlib; importlib.import_module({mod!r}); "
    "loaded = sorted(m for m in sys.modules "
    "if m.startswith({pkg!r} + '.research') or 'datasetBuilder' in m); "
    "print('|'.join(loaded))"
)


def _closure_size(module: str) -> int:
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE.format(mod=module, pkg=PACKAGE)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        pytest.fail(f"importing {module} failed:\n{proc.stderr}")
    return int(proc.stdout.strip())


@pytest.mark.parametrize(("module", "ceiling"), CLOSURE_CEILINGS)
def test_import_closure_stays_bounded(module: str, ceiling: int) -> None:
    size = _closure_size(module)
    assert size <= ceiling, (
        f"{module} now imports {size} internal modules (ceiling {ceiling}). "
        "Something added an eager import to a package __init__ or to a module "
        "on this path; import it lazily or move the dependency."
    )


@pytest.mark.parametrize("module", RESEARCH_FREE_ENTRY_POINTS)
def test_entry_point_closure_contains_no_training_module(module: str) -> None:
    """Importing a runtime entry point must not load research/ or the builder.

    Static analysis can be satisfied by a deferred import that still runs on
    every call. This measures what is actually in `sys.modules` after the
    import, which is the claim that matters: the training stack — XGBoost
    trainers, walk-forward harnesses, dataset builders — is not carried by the
    runtime.
    """

    proc = subprocess.run(
        [sys.executable, "-c", _RESEARCH_PROBE.format(mod=module, pkg=PACKAGE)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    loaded = [name for name in proc.stdout.strip().split("|") if name]
    assert not loaded, (
        f"importing {module} loaded training modules: {loaded}. The runtime "
        "closure must not contain research/ or data.fundamental.datasetBuilder."
    )


def test_package_root_import_is_cheap() -> None:
    """Importing the package alone must not load the pipeline."""

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import investment_research, sys; "
                "print(len([m for m in sys.modules "
                "if m.startswith('investment_research')])); "
                "print('pandas' in sys.modules)"
            ),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    count, pandas_loaded = proc.stdout.split()
    assert int(count) <= 5, (
        f"importing the package root loaded {count} internal modules; "
        "the root __init__ must stay lazy"
    )
    assert pandas_loaded == "False", (
        "importing the package root loaded pandas; the scientific stack must "
        "not be pulled in until a module that needs it is imported"
    )


def test_deprecated_top_level_reexports_still_resolve() -> None:
    """The lazy PEP 562 re-exports keep the documented spelling working."""

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from investment_research import run_live_pipeline, build_graph; "
                "print(callable(run_live_pipeline) and callable(build_graph))"
            ),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "True"
