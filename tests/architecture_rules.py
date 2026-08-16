"""Shared machinery for the architectural boundary tests.

This module answers two questions about the source tree:

1. Which architectural layer does a module belong to?
2. Which internal imports does it perform, and are they deferred?

It is deliberately import-free with respect to the package under test: every
answer comes from parsing source with ``ast``, so the rules can be checked
without loading pandas, XGBoost, or any provider client.

The layer map covers **both** the current module locations and their post-
migration targets. That is what lets one checked-in rule set apply before,
during, and after the restructure described in
``docs/ARCHITECTURE_RESTRUCTURE_MASTER_PLAN.md``.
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
    "data.projection": frozenset({"platform", "contracts", "data.store"}),
    "data.ingestion": frozenset(
        {
            "platform",
            "contracts",
            "data.store",
            "data.acquisition",
            "data.reference",
            "data.projection",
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
    # --- platform kernel (current locations, then target) ---
    ("paths", "platform"),
    ("environment", "platform"),
    ("native_runtime", "platform"),
    ("platform", "platform"),
    ("config.storage", "platform"),
    ("config.india_data", "platform"),
    # --- contracts ---
    ("contracts", "contracts"),
    # config/fundamental.py is scoring policy wearing a config filename (W9).
    ("config.fundamental", "scoring"),
    ("config", "platform"),
    # --- data plane ---
    ("data.store", "data.store"),
    ("data.reference", "data.reference"),
    ("data.market_screener", "data.store"),
    ("data.providers", "data.acquisition"),
    ("data.acquisition", "data.acquisition"),
    ("data.web_search", "data.acquisition"),
    ("data.adapters", "data.projection"),
    ("data.projection", "data.projection"),
    ("data.ingestion", "data.ingestion"),
    ("data.snapshots", "data.domain"),
    ("data.evidence", "data.domain"),
    ("data.news", "data.domain"),
    ("data.imports", "data.domain"),
    ("data.screener_import", "data.domain"),
    ("data.ownership.signals", "analysis"),
    ("data.ownership.model_features", "analysis"),
    ("data.ownership.india", "data.acquisition"),
    ("data.ownership.us", "data.acquisition"),
    ("data.ownership.discovery", "data.acquisition"),
    ("data.ownership.cli", "interfaces"),
    ("data.ownership", "data.domain"),
    ("data.model_integrity", "analysis"),
    # data/fundamental/ is the largest misfiled package: runtime data access,
    # reference data, ingestion, and offline research all share one directory.
    ("data.fundamental.schemas", "contracts"),
    ("data.fundamental.india_sectors", "data.reference"),
    ("data.fundamental.sector_fallbacks", "data.reference"),
    ("data.fundamental.fmp", "data.acquisition"),
    ("data.fundamental.market_data", "data.acquisition"),
    ("data.fundamental.download_india_nse_data", "data.ingestion"),
    ("data.fundamental.build_india_price_store", "data.ingestion"),
    ("data.fundamental.datasetBuilder", "research"),
    ("data.fundamental.india_bhavcopy_stores", "research"),
    ("data.fundamental.prepare_india_bhavcopy_stores", "research"),
    ("data.fundamental.build_india_membership_store", "research"),
    ("data.fundamental.evaluate_india_dataset", "research"),
    ("data.fundamental.check_india_dataset_readiness", "research"),
    ("data.fundamental.check_india_fmp_coverage", "research"),
    ("data.fundamental.check_india_nsetools_history_coverage", "research"),
    ("data.fundamental.check_india_provider_coverage", "research"),
    ("data.fundamental.check_india_yfinance_coverage", "research"),
    ("data.fundamental.check_us_forex_provider_coverage", "research"),
    ("data.fundamental", "data.domain"),
    ("data", "data.domain"),
    # --- analysis ---
    ("agents", "analysis"),
    ("analysis", "analysis"),
    ("orchestration.regime.schemas", "contracts"),
    ("orchestration.regime.regime_cli", "interfaces"),
    ("orchestration.regime", "analysis"),
    ("orchestration.regime_cli", "interfaces"),
    # --- scoring ---
    ("orchestration.combiner.schemas", "contracts"),
    ("orchestration.combiner", "scoring"),
    ("scoring", "scoring"),
    ("output", "scoring"),
    # --- reporting ---
    ("orchestration.reports.view_models", "contracts"),
    ("orchestration.reports.capital_returns", "analysis"),
    ("orchestration.reports.valuation", "analysis"),
    ("orchestration.reports.long_term_analysis", "analysis"),
    ("orchestration.reports", "reporting"),
    ("reporting", "reporting"),
    # --- pipeline ---
    ("orchestration", "pipeline"),
    ("pipeline", "pipeline"),
    # --- xmaf: an absorbed project spanning three target layers ---
    ("xmaf.connectors.schemas", "contracts"),
    ("xmaf.connectors", "data.acquisition"),
    ("xmaf.state_machine.nodes.sentiment_node.schemas", "contracts"),
    ("xmaf.state_machine.nodes.sentiment_node", "analysis"),
    ("xmaf.state_machine", "pipeline"),
    ("xmaf.backtesting", "research"),
    ("xmaf.computational_engines", "analysis"),
    ("xmaf.output_layer", "reporting"),
    ("xmaf.main", "interfaces"),
    ("xmaf", "analysis"),
    # --- research ---
    ("models", "research"),
    ("research", "research"),
    # --- interfaces ---
    ("cli", "interfaces"),
    ("api", "interfaces"),
    ("__main__", "interfaces"),
    ("interfaces", "interfaces"),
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
