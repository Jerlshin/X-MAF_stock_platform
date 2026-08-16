"""Record a machine-readable snapshot of the package's import structure.

This exists to make the architecture restructure verifiable: Phase 0 records a
baseline, and every later phase diffs against it. It performs pure AST analysis
plus optional subprocess import-closure measurement, and never imports the
package into its own process.

Usage:
    python scripts/architecture_baseline.py --out docs/history/phase0_import_baseline.json
    python scripts/architecture_baseline.py --compare docs/history/phase0_import_baseline.json
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

PACKAGE = "investment_research"

# Modules whose top-level import closure is measured. These are the ones the
# master plan's §3.3 table tracks, so the numbers stay comparable across phases.
CLOSURE_TARGETS = [
    f"{PACKAGE}.paths",
    f"{PACKAGE}.platform.paths",
    f"{PACKAGE}.config.storage",
    f"{PACKAGE}.data.store.engine",
    f"{PACKAGE}.orchestration.reports.retail_view",
    f"{PACKAGE}.data.ingestion.india_pipeline",
    f"{PACKAGE}.agents.fundamental.runner",
    f"{PACKAGE}.data.news.cli",
    f"{PACKAGE}.orchestration.live_runner",  # shim; kept for baseline comparability
    f"{PACKAGE}.pipeline.runner",
    f"{PACKAGE}.cli",
]

_CLOSURE_PROBE = (
    "import sys, importlib; importlib.import_module({mod!r}); "
    "print(len([m for m in sys.modules if m == {pkg!r} or m.startswith({pkg!r} + '.')]))"
)


def module_name(path: Path, source_root: Path) -> str:
    rel = path.relative_to(source_root).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _resolve_relative(module: str, node: ast.ImportFrom) -> str | None:
    """Resolve a relative `from . import x` to an absolute module name."""
    if not node.level:
        return node.module
    base = module.split(".")
    # level 1 means "current package", so drop the module's own name first.
    trim = node.level - 1
    package = base[: len(base) - trim] if trim else base
    if node.module:
        return ".".join([*package, node.module])
    return ".".join(package)


def collect(source_root: Path) -> dict[str, Any]:
    edges: list[dict[str, Any]] = []
    modules: list[str] = []
    deferred_count = 0

    for path in sorted(source_root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        name = module_name(path, source_root)
        modules.append(name)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue

        # A node is "deferred" when it is not at module scope, i.e. it sits
        # inside a function or method body and only executes when called.
        toplevel: set[int] = set()
        for node in tree.body:
            for sub in ast.walk(node):
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    if isinstance(node, (ast.Import, ast.ImportFrom, ast.If, ast.Try)):
                        toplevel.add(id(sub))

        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                resolved = _resolve_relative(name, node)
                if resolved:
                    targets = [resolved]
            else:
                continue

            for target in targets:
                if not (target == PACKAGE or target.startswith(PACKAGE + ".")):
                    continue
                is_deferred = id(node) not in toplevel
                deferred_count += is_deferred
                edges.append(
                    {
                        "from": name,
                        "to": target,
                        "line": node.lineno,
                        "deferred": is_deferred,
                    }
                )

    inbound = Counter(edge["to"] for edge in edges)
    return {
        "package": PACKAGE,
        "module_count": len(modules),
        "edge_count": len(edges),
        "deferred_edge_count": deferred_count,
        "modules": sorted(modules),
        "edges": sorted(edges, key=lambda e: (e["from"], e["line"])),
        "most_depended_upon": inbound.most_common(20),
    }


def measure_closures(python: str) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for target in CLOSURE_TARGETS:
        proc = subprocess.run(
            [python, "-c", _CLOSURE_PROBE.format(mod=target, pkg=PACKAGE)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            last = proc.stderr.strip().splitlines()
            results[target] = {"error": last[-1] if last else "import failed"}
        else:
            results[target] = int(proc.stdout.strip())
    return results


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path("src"))
    parser.add_argument("--out", type=Path, help="Write the baseline JSON here.")
    parser.add_argument(
        "--compare",
        type=Path,
        help="Compare the current tree against a previously recorded baseline.",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="Interpreter used for import-closure measurement.",
    )
    parser.add_argument(
        "--skip-closures",
        action="store_true",
        help="Skip subprocess closure measurement (AST analysis only).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    snapshot = collect(args.source_root.resolve())
    if not args.skip_closures:
        snapshot["import_closures"] = measure_closures(args.python)

    if args.compare:
        previous = json.loads(args.compare.read_text(encoding="utf-8"))
        print(f"modules: {previous['module_count']} -> {snapshot['module_count']}")
        print(f"edges:   {previous['edge_count']} -> {snapshot['edge_count']}")
        print(
            f"deferred:{previous['deferred_edge_count']} -> "
            f"{snapshot['deferred_edge_count']}"
        )
        before = {(e["from"], e["to"]) for e in previous["edges"]}
        after = {(e["from"], e["to"]) for e in snapshot["edges"]}
        for pair in sorted(after - before):
            print(f"  + {pair[0]} -> {pair[1]}")
        for pair in sorted(before - after):
            print(f"  - {pair[0]} -> {pair[1]}")

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.out}")
    elif not args.compare:
        print(json.dumps({k: v for k, v in snapshot.items() if k != "edges"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
