"""Shared machinery for the architectural boundary tests.

This module answers two questions about the source tree:

1. Which architectural layer does a module belong to?
2. Which internal imports does it perform, and are they deferred?

It is deliberately import-free with respect to the package under test: every
answer comes from parsing source with ``ast``, so the rules can be checked
without loading pandas, XGBoost, or any provider client.

The layer map names only the delivered boundaries. It used to carry the
pre-migration locations alongside their targets so one rule set could apply
throughout the restructure; those paths no longer exist, and keeping dead
prefixes would let a module quietly reappear at an old location and still be
classified.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

PACKAGE = "investment_research"
REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_ROOT = REPO_ROOT / "src"
PACKAGE_ROOT = SOURCE_ROOT / PACKAGE

# Architectural layers, lowest first. The index is the layer's rank; a module
# may only import from layers its allow-list names.
LAYERS = (
    "platform",
    "contracts",
    "data.store",
    "data.reference",
    "data.acquisition",
    "data.projection",
    "data.ingestion",
    "data.domain",
    "analysis",
    "scoring",
    "reporting",
    "pipeline",
    "interfaces",
    "research",
)

# What each layer is permitted to import. Absent from a layer's set means
# forbidden. A layer may always import itself.
ALLOWED: dict[str, frozenset[str]] = {
    "platform": frozenset(),
    "contracts": frozenset({"platform"}),
    "data.store": frozenset({"platform", "contracts"}),
    "data.reference": frozenset({"platform", "contracts"}),
    "data.acquisition": frozenset(
        {"platform", "contracts", "data.store", "data.reference"}
    ),
    # `data.reference` was added during the consolidation pass. Projection's job
    # is market-specific normalisation, and the canonical sector vocabulary and
    # symbol aliases are what it normalises *to*; both of its neighbours
    # (acquisition and ingestion) already read it. The edge is safe to permit
    # because `data.reference` is now an I/O-free layer, enforced by
    # `test_io_free_layers_do_not_import_io_libraries` — the alias store, which
    # was the one module there that opened a socket and a database, moved to
    # `data/evidence/`. Without that guarantee this would be a hole.
    "data.projection": frozenset(
        {"platform", "contracts", "data.store", "data.reference"}
    ),
    # `data.domain` was added during the consolidation pass. Ingestion's defining
    # effect is "acquire, normalise, persist", and the domain stores are the
    # persistence. `ownership_refresh.py` and `peer_refresh.py` exist precisely
    # to hold the provider-calling writers; forbidding them to name the store
    # they write to only pushes the write back up into `analysis/` or
    # `pipeline/`, which is what this migration removed. The plan's allow-list
    # predates those modules.
    "data.ingestion": frozenset(
        {
            "platform",
            "contracts",
            "data.store",
            "data.acquisition",
            "data.reference",
            "data.projection",
            "data.domain",
        }
    ),
    "data.domain": frozenset(
        {"platform", "contracts", "data.store", "data.acquisition", "data.reference"}
    ),
    "analysis": frozenset({"platform", "contracts"}),
    "scoring": frozenset({"platform", "contracts"}),
    "reporting": frozenset({"platform", "contracts"}),
    "pipeline": frozenset(
        {
            "platform",
            "contracts",
            "data.store",
            "data.reference",
            "data.acquisition",
            "data.projection",
            "data.ingestion",
            "data.domain",
            "analysis",
            "scoring",
            "reporting",
        }
    ),
    # `reporting` was added during the consolidation pass, to stop the
    # allow-list contradicting a documented invariant. CLAUDE.md's "One typed
    # view" rule says retail, analyst, **API**, and PDF all render from
    # `reporting/retail_view.py`; the HTTP worker therefore has to import it,
    # and the alternative — assembling a second JSON shape inside the router —
    # is the exact duplication that invariant exists to prevent. `interfaces`
    # sits above `reporting` in the layer order, so the edge points downward.
    "interfaces": frozenset(
        {
            "platform",
            "contracts",
            "data.store",
            "data.reference",
            "data.acquisition",
            "data.projection",
            "data.ingestion",
            "data.domain",
            "reporting",
            "pipeline",
        }
    ),
    "research": frozenset(
        {
            "platform",
            "contracts",
            "data.store",
            "data.reference",
            "data.acquisition",
            "data.projection",
            "data.ingestion",
            "data.domain",
            "analysis",
        }
    ),
}

# Longest-prefix-wins map from module path to layer. Order does not matter;
# resolution picks the most specific matching prefix.
_LAYER_PREFIXES: tuple[tuple[str, str], ...] = (
    # --- platform kernel ---
    ("platform", "platform"),
    # --- contracts ---
    ("contracts", "contracts"),
    # --- data plane ---
    ("data.store", "data.store"),
    ("data.reference", "data.reference"),
    ("data.acquisition", "data.acquisition"),
    ("data.projection", "data.projection"),
    ("data.ingestion", "data.ingestion"),
    ("data.snapshots", "data.domain"),
    ("data.evidence", "data.domain"),
    ("data.imports", "data.domain"),
    ("data.ownership.india", "data.acquisition"),
    ("data.ownership.us", "data.acquisition"),
    ("data.ownership.discovery", "data.acquisition"),
    ("data.ownership", "data.domain"),
    ("data", "data.domain"),
    # --- analysis ---
    ("analysis", "analysis"),
    # --- scoring ---
    ("scoring", "scoring"),
    # --- reporting ---
    ("reporting", "reporting"),
    # --- pipeline ---
    ("pipeline", "pipeline"),
    # --- interfaces ---
    ("interfaces", "interfaces"),
    ("api", "interfaces"),
    ("__main__", "interfaces"),
    # --- research ---
    ("research", "research"),
)


@dataclass(frozen=True)
class ImportEdge:
    """One internal import, with the source location that produced it."""

    source_module: str
    target_module: str
    source_layer: str
    target_layer: str
    lineno: int
    deferred: bool

    @property
    def key(self) -> str:
        """Stable identity used by the recorded baseline."""

        return f"{self.source_module} -> {self.target_module}"

    def describe(self) -> str:
        kind = "deferred" if self.deferred else "top-level"
        return (
            f"{self.source_module}:{self.lineno} ({self.source_layer}) "
            f"--{kind}--> {self.target_module} ({self.target_layer})"
        )


def layer_of(module: str) -> str:
    """Return the architectural layer for a fully-qualified module name."""

    relative = module[len(PACKAGE) + 1 :] if module.startswith(PACKAGE + ".") else ""
    if not relative:
        return "platform"  # the package root itself holds only lazy re-exports

    best_layer = "data.domain"
    best_length = -1
    for prefix, layer in _LAYER_PREFIXES:
        if relative == prefix or relative.startswith(prefix + "."):
            if len(prefix) > best_length:
                best_layer, best_length = layer, len(prefix)
    if best_length < 0:
        raise AssertionError(f"module {module!r} is not mapped to a layer")
    return best_layer


def module_name(path: Path) -> str:
    relative = path.relative_to(SOURCE_ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _is_type_checking_guard(node: ast.AST) -> bool:
    """True for `if TYPE_CHECKING:` / `if typing.TYPE_CHECKING:` blocks.

    Imports inside such a block never execute, so they create no runtime
    dependency and are not a boundary crossing.
    """

    if not isinstance(node, ast.If):
        return False
    test = node.test
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _internal_imports(tree: ast.AST, module: str) -> list[tuple[str, int, bool]]:
    """Yield (target, lineno, deferred) for every internal import in a module."""

    found: list[tuple[str, int, bool]] = []

    def resolve(node: ast.ImportFrom) -> str | None:
        if not node.level:
            return node.module
        base = module.split(".")
        trim = node.level - 1
        package = base[: len(base) - trim] if trim else base
        return ".".join([*package, node.module]) if node.module else ".".join(package)

    def visit(node: ast.AST, deferred: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if _is_type_checking_guard(child):
                continue
            # Entering a function body means the import only runs when called.
            nested = deferred or isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef)
            )
            if isinstance(child, ast.Import):
                for alias in child.names:
                    if alias.name == PACKAGE or alias.name.startswith(PACKAGE + "."):
                        found.append((alias.name, child.lineno, deferred))
            elif isinstance(child, ast.ImportFrom):
                target = resolve(child)
                if target and (target == PACKAGE or target.startswith(PACKAGE + ".")):
                    found.append((target, child.lineno, deferred))
            visit(child, nested)

    visit(tree, False)
    return found


def collect_edges() -> list[ImportEdge]:
    """Parse every module under src/ and return its internal import edges."""

    edges: list[ImportEdge] = []
    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        source_module = module_name(path)
        source_layer = layer_of(source_module)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for target, lineno, deferred in _internal_imports(tree, source_module):
            edges.append(
                ImportEdge(
                    source_module=source_module,
                    target_module=target,
                    source_layer=source_layer,
                    target_layer=layer_of(target),
                    lineno=lineno,
                    deferred=deferred,
                )
            )
    return edges


def is_violation(edge: ImportEdge) -> bool:
    """True when an edge crosses a boundary its layer is not allowed to cross."""

    if edge.source_layer == edge.target_layer:
        return False
    return edge.target_layer not in ALLOWED[edge.source_layer]


def source_files() -> list[Path]:
    return [
        path
        for path in sorted(PACKAGE_ROOT.rglob("*.py"))
        if "__pycache__" not in path.parts
    ]
