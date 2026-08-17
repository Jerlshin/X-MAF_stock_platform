"""Importing a module must not mutate the process environment.

The README states that library callers manage ``os.environ`` themselves and
that only executable entry points load a dotenv file. That guarantee is broken
by any module that reads or writes the environment at import time: the caller's
configuration is silently overridden by whatever happens to be on disk.

``platform.native_runtime`` is the one deliberate exception — it must set
thread caps before any scientific library initialises its native pools, which
can only happen at import.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE = "investment_research"
SOURCE_ROOT = Path(__file__).resolve().parent.parent / "src"
PACKAGE_ROOT = SOURCE_ROOT / PACKAGE

# Modules allowed to change os.environ at import, with the reason.
ENV_MUTATION_ALLOWED = {
    # Thread caps must be applied before NumPy/XGBoost initialise. Documented
    # in native_runtime.py and in docs/ARCHITECTURE.md §5.
    f"{PACKAGE}.platform.native_runtime": (
        "native thread caps must precede scientific imports"
    ),
    f"{PACKAGE}": "package root calls configure_native_runtime()",
}

# Modules with a known import-time environment mutation that predates this
# test. Each entry is a defect with a scheduled fix, not an approved pattern.
#
# Empty as of the platform-kernel phase: agents/fundamental/llm_provider.py no
# longer calls its private dotenv loader at module scope, so the rule below is
# now enforced with no exceptions.
KNOWN_OFFENDERS: dict[str, str] = {}

_PROBE = """
import json, os, sys
before = dict(os.environ)
import importlib
importlib.import_module({mod!r})
after = dict(os.environ)
changed = sorted(
    key for key in set(before) | set(after)
    if before.get(key) != after.get(key)
)
print(json.dumps(changed))
"""


def _candidate_modules() -> list[str]:
    modules: list[str] = []
    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        parts = list(path.relative_to(SOURCE_ROOT).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        module = ".".join(parts)
        if module in ENV_MUTATION_ALLOWED:
            continue
        modules.append(module)
    return modules


def _module_exists(module: str) -> bool:
    relative = module.removeprefix(PACKAGE).lstrip(".").replace(".", "/")
    if not relative:
        return (PACKAGE_ROOT / "__init__.py").exists()
    return (PACKAGE_ROOT / f"{relative}.py").exists() or (
        PACKAGE_ROOT / relative / "__init__.py"
    ).exists()


def _env_changes(module: str) -> list[str] | None:
    """Return env keys changed by importing `module`, or None if unimportable."""

    env = dict(os.environ)
    # Pre-set the thread vars so native_runtime's setdefault is a no-op and we
    # observe only the module's own mutations.
    for name in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        env.setdefault(name, "1")

    proc = subprocess.run(
        [sys.executable, "-c", _PROBE.format(mod=module)],
        capture_output=True,
        text=True,
        env=env,
    )
    if proc.returncode != 0:
        return None  # optional dependency missing; not this test's concern
    import json

    return json.loads(proc.stdout.strip())


def _module_path(module: str) -> Path:
    relative = module.removeprefix(PACKAGE + ".").replace(".", "/")
    candidate = PACKAGE_ROOT / f"{relative}.py"
    return candidate if candidate.exists() else PACKAGE_ROOT / relative / "__init__.py"


def _writes_environ_at_import(module: str) -> bool:
    """True when importing `module` runs code that assigns to os.environ.

    Checked statically rather than by importing, because the dotenv defect
    fires only when a .env file happens to exist on disk — a dynamic probe
    would pass or fail depending on the developer's working tree.

    Detects the actual pattern in the tree: a module-scope call to a
    same-module function whose body assigns into ``os.environ``.
    """

    import ast

    tree = ast.parse(_module_path(module).read_text(encoding="utf-8"))

    def assigns_environ(node: ast.AST) -> bool:
        for sub in ast.walk(node):
            targets: list[ast.expr] = []
            if isinstance(sub, ast.Assign):
                targets = list(sub.targets)
            elif isinstance(sub, (ast.AugAssign, ast.AnnAssign)):
                targets = [sub.target]
            for target in targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Attribute)
                    and target.value.attr == "environ"
                ):
                    return True
            if (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr in {"setdefault", "update", "pop"}
                and isinstance(sub.func.value, ast.Attribute)
                and sub.func.value.attr == "environ"
            ):
                return True
        return False

    mutating_functions = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and assigns_environ(node)
    }

    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            func = node.value.func
            if isinstance(func, ast.Name) and func.id in mutating_functions:
                return True
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)) and assigns_environ(
            node
        ):
            return True
    return False


@pytest.mark.parametrize("module", sorted(KNOWN_OFFENDERS))
def test_known_env_mutating_modules_are_still_tracked(module: str) -> None:
    """Fails once a recorded defect is fixed, so the list cannot go stale."""

    if not _writes_environ_at_import(module):
        pytest.fail(
            f"{module} no longer mutates os.environ at import "
            f"({KNOWN_OFFENDERS[module]} appears fixed). Remove it from "
            "KNOWN_OFFENDERS so the guarantee becomes enforced."
        )


def test_no_undeclared_module_mutates_environment_at_import() -> None:
    """No module outside the documented exceptions writes os.environ at import."""

    declared = set(ENV_MUTATION_ALLOWED) | set(KNOWN_OFFENDERS)
    offenders = [
        module
        for module in _candidate_modules()
        if module not in declared and _writes_environ_at_import(module)
    ]
    assert not offenders, (
        "These modules mutate os.environ at import time, which silently "
        "overrides a library caller's configuration:\n  " + "\n  ".join(offenders)
    )


# One module per architectural layer. The full tree is too slow to probe on
# every run (one subprocess per module), so this is the dynamic spot-check that
# backs up the static rule above.
#
# Every entry named a pre-migration path until the consolidation pass: eight of
# the nine modules listed here no longer existed, `_env_changes` returned None
# for each of them, and the test passed while asserting nothing at all. That is
# the module-list form of the stale-`patch()` defect the migration plan warns
# about, so `test_representative_modules_still_exist` now fails loudly if the
# list goes stale again instead of quietly emptying itself.
REPRESENTATIVE_MODULES = [
    f"{PACKAGE}.platform.paths",
    f"{PACKAGE}.platform.environment",
    f"{PACKAGE}.platform.settings.storage",
    f"{PACKAGE}.contracts.fundamentals",
    f"{PACKAGE}.data.store.engine",
    f"{PACKAGE}.data.reference.universes",
    f"{PACKAGE}.data.snapshots.store",
    f"{PACKAGE}.analysis.regime.engine",
    f"{PACKAGE}.scoring.rules",
    f"{PACKAGE}.reporting.retail_view",
    f"{PACKAGE}.pipeline.state",
    f"{PACKAGE}.interfaces.http.schemas",
]


def test_representative_modules_still_exist() -> None:
    """A module that no longer exists makes the probe below vacuous."""

    missing = [module for module in REPRESENTATIVE_MODULES if not _module_exists(module)]
    assert not missing, (
        "REPRESENTATIVE_MODULES names modules that no longer exist, so the "
        "environment probe silently skips them:\n  " + "\n  ".join(missing)
    )


def test_representative_modules_do_not_mutate_environment() -> None:
    """A sample of layer-representative modules must import cleanly."""

    offenders: list[str] = []
    unimportable: list[str] = []
    for module in REPRESENTATIVE_MODULES:
        changed = _env_changes(module)
        if changed is None:
            unimportable.append(module)
            continue
        if changed:
            offenders.append(f"{module} changed {changed}")
    assert not offenders, (
        "Importing these modules mutated os.environ:\n  " + "\n  ".join(offenders)
    )
    # A module that exists but will not import is a missing optional dependency,
    # not an environment mutation — but every one of them weakens this probe, so
    # at least one layer representative must actually have been measured.
    assert len(unimportable) < len(REPRESENTATIVE_MODULES), (
        "No representative module could be imported, so nothing was measured: "
        + ", ".join(unimportable)
    )


def test_allow_list_names_real_modules() -> None:
    """An exception for a module that does not exist is not an exception."""

    missing = [
        module
        for module in ENV_MUTATION_ALLOWED
        if module != PACKAGE and not _module_exists(module)
    ]
    assert not missing, (
        "ENV_MUTATION_ALLOWED names modules that do not exist, so the rule "
        "below is not actually granting them anything:\n  " + "\n  ".join(missing)
    )


def test_allowed_modules_are_documented() -> None:
    """Every exception carries a written reason."""

    for module, reason in {**ENV_MUTATION_ALLOWED, **KNOWN_OFFENDERS}.items():
        assert reason and len(reason) > 10, f"{module} needs a real justification"
