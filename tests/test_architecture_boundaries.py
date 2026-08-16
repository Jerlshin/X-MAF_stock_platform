"""Enforce the architectural dependency rules in docs/ARCHITECTURE.md.

The rules are checked by parsing source, never by importing it, so a violation
is reported as a boundary failure rather than an ImportError.

**Recording mode.** The restructure is incremental, so this test starts from a
checked-in inventory of the violations that already existed when it was written
(`tests/fixtures/architecture_baseline.json`). A *new* violation fails the
build; a *fixed* violation fails too, because the baseline must shrink
deliberately rather than drift. Migration phases therefore end with the
baseline regenerated and reviewed in the diff:

    python -m tests.test_architecture_boundaries --record

Layers that are fully migrated get a hard rule in `ENFORCED_LAYERS`, which
admits no grandfathered exceptions at all.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

from tests.architecture_rules import (
    ALLOWED,
    LAYERS,
    collect_edges,
    is_violation,
    layer_of,
    source_files,
)

BASELINE_PATH = Path(__file__).resolve().parent / "fixtures" / "architecture_baseline.json"

# Layers migrated to their target boundary. These admit zero exceptions: any
# violation fails immediately, whether or not it is in the recorded baseline.
# Each phase that completes a boundary adds its layer here.
#
# scoring/ is enforced: it imports only contracts/ and platform/. That is what
# makes the display-only guarantee structural rather than conventional — the
# capital-returns, valuation, and long-term engines are simply unreachable from
# the code that computes a published score.
ENFORCED_LAYERS: frozenset[str] = frozenset({"scoring"})

# Modules that may perform I/O. Everything in contracts/ and reporting/ must be
# free of these, because a type definition or a renderer that can open a socket
# breaks replay determinism.
IO_MODULES = frozenset(
    {
        "sqlite3",
        "sqlalchemy",
        "requests",
        "httpx",
        "urllib.request",
        "urllib3",
        "yfinance",
        "socket",
        "praw",
        "alpaca",
    }
)

# reporting/ joins contracts/ here at the end of Phase 7. A renderer that can
# open a socket or a database is not a deterministic function of the state it
# was handed, which breaks replay and the golden-view contract alike.
IO_FREE_LAYERS = frozenset({"contracts", "reporting"})


def _load_baseline() -> dict:
    if not BASELINE_PATH.exists():
        return {"violations": [], "deferred_internal_imports": []}
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def _current_violations() -> list[str]:
    return sorted({edge.key for edge in collect_edges() if is_violation(edge)})


def _current_deferred() -> list[str]:
    return sorted({edge.key for edge in collect_edges() if edge.deferred})


def test_layer_map_is_total_and_consistent() -> None:
    """Every source module maps to a declared layer with a declared allow-list."""

    for path in source_files():
        relative = path.relative_to(Path(__file__).resolve().parent.parent / "src")
        module = ".".join(relative.with_suffix("").parts).removesuffix(".__init__")
        layer = layer_of(module)
        assert layer in LAYERS, f"{module}: unknown layer {layer!r}"
        assert layer in ALLOWED, f"{layer!r} has no allow-list"

    for layer, allowed in ALLOWED.items():
        assert layer in LAYERS, f"allow-list names unknown layer {layer!r}"
        unknown = allowed - set(LAYERS)
        assert not unknown, f"{layer!r} allows unknown layers {sorted(unknown)}"


def test_no_new_boundary_violations() -> None:
    """The set of layering violations matches the recorded baseline exactly."""

    baseline = set(_load_baseline()["violations"])
    current = set(_current_violations())

    added = sorted(current - baseline)
    removed = sorted(baseline - current)

    detail = []
    if added:
        edges = {e.key: e for e in collect_edges() if is_violation(e)}
        detail.append(
            "New architectural violations introduced:\n  "
            + "\n  ".join(edges[key].describe() for key in added)
        )
    if removed:
        detail.append(
            "Violations fixed but still listed in the baseline — regenerate it "
            "with `python -m tests.test_architecture_boundaries --record`:\n  "
            + "\n  ".join(removed)
        )
    assert not detail, "\n\n".join(detail)


def test_enforced_layers_have_no_violations() -> None:
    """Migrated layers admit no grandfathered exceptions."""

    offenders = [
        edge.describe()
        for edge in collect_edges()
        if is_violation(edge) and edge.source_layer in ENFORCED_LAYERS
    ]
    assert not offenders, "Violations in fully-enforced layers:\n  " + "\n  ".join(
        offenders
    )


# The one import of research/ from outside it that is allowed to exist, and why.
# Each entry is "<source module> -> <research module>" and must be deferred, so
# it cannot enter any runtime import closure.
RESEARCH_IMPORT_ALLOW_LIST: dict[str, str] = {
    "investment_research.data.ingestion.bhavcopy.download -> "
    "investment_research.research.datasets.prepare_india_bhavcopy_stores": (
        "Reachable only through this tool's own --prepare-stores flag. The "
        "runtime India pipeline sets prepare_stores=False, so building the "
        "offline dataset stores never enters a runtime closure."
    ),
}


def test_nothing_outside_research_imports_research() -> None:
    """The hard rule: the training stack is not on any runtime path.

    Research is exploratory, network-heavy, XGBoost-heavy, and legitimately
    non-deterministic. Runtime must be deterministic, point-in-time safe,
    cache-first, and cheap to import. Interleaving them lets research's
    mutability leak toward the scoring path, so the boundary is one-way and the
    exceptions are enumerated rather than tolerated.
    """

    offenders: list[str] = []
    for edge in collect_edges():
        if edge.target_layer != "research" or edge.source_layer == "research":
            continue
        if edge.key in RESEARCH_IMPORT_ALLOW_LIST:
            assert edge.deferred, (
                f"{edge.key} is allow-listed but is now a top-level import. "
                "An allow-listed research import must stay deferred, or it "
                "enters the runtime closure."
            )
            continue
        offenders.append(edge.describe())
    assert not offenders, (
        "Modules outside research/ import research/:\n  " + "\n  ".join(offenders)
    )


def test_research_import_allow_list_has_no_stale_entries() -> None:
    """An allow-list entry that no longer exists must be deleted, not kept."""

    current = {
        edge.key
        for edge in collect_edges()
        if edge.target_layer == "research" and edge.source_layer != "research"
    }
    stale = sorted(set(RESEARCH_IMPORT_ALLOW_LIST) - current)
    assert not stale, f"Remove these resolved research-import exceptions: {stale}"


def test_io_free_layers_do_not_import_io_libraries() -> None:
    """contracts/ must not import a database, HTTP, or provider library."""

    root = Path(__file__).resolve().parent.parent / "src"
    offenders: list[str] = []
    for path in source_files():
        module = ".".join(
            path.relative_to(root).with_suffix("").parts
        ).removesuffix(".__init__")
        if layer_of(module) not in IO_FREE_LAYERS:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            for name in names:
                root_name = name.split(".")[0]
                if root_name in IO_MODULES or name in IO_MODULES:
                    offenders.append(f"{module}:{node.lineno} imports {name}")
    assert not offenders, "I/O-free layers import I/O libraries:\n  " + "\n  ".join(
        offenders
    )


def test_deferred_internal_imports_are_recorded() -> None:
    """Every function-local internal import is on the reviewed inventory.

    Deferred imports are how this codebase has historically hidden dependency
    cycles: moving an import into a function body makes the cycle invisible to
    every static tool while leaving it fully present at runtime. Requiring each
    one to be listed makes adding another a visible decision.
    """

    baseline = set(_load_baseline()["deferred_internal_imports"])
    current = set(_current_deferred())

    added = sorted(current - baseline)
    removed = sorted(baseline - current)

    detail = []
    if added:
        edges = {e.key: e for e in collect_edges() if e.deferred}
        detail.append(
            "New deferred internal imports (justify, or import at module "
            "scope):\n  " + "\n  ".join(edges[key].describe() for key in added)
        )
    if removed:
        detail.append(
            "Deferred imports removed but still listed — regenerate the "
            "baseline:\n  " + "\n  ".join(removed)
        )
    assert not detail, "\n\n".join(detail)


def _record() -> None:
    """Rewrite the baseline from the current tree."""

    payload = {
        "_comment": (
            "Recorded architectural debt. Regenerate with "
            "`python -m tests.test_architecture_boundaries --record` at the end "
            "of a migration phase, and review the diff: entries should only "
            "ever be removed."
        ),
        "violations": _current_violations(),
        "deferred_internal_imports": _current_deferred(),
    }
    BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
    BASELINE_PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(
        f"recorded {len(payload['violations'])} violations and "
        f"{len(payload['deferred_internal_imports'])} deferred imports "
        f"-> {BASELINE_PATH}"
    )


if __name__ == "__main__":
    import sys

    if "--record" in sys.argv:
        _record()
    else:
        print(f"{len(_current_violations())} violations")
        print(f"{len(_current_deferred())} deferred internal imports")
