"""Relocate a module and rewrite every reference to it.

Written for the architecture restructure. Doing these moves by hand across
~250 source files and ~90 test modules is error-prone in a way that is easy to
miss: a stale string in a `patch("...")` target silently patches nothing and
the test keeps passing while testing the wrong object.

The rewrite is word-boundary anchored so `data.fundamental.schemas` never
matches `data.fundamental.schemas_extra`, and it covers the three spellings
that appear in this tree:

    from investment_research.a.b import Name
    import investment_research.a.b
    patch("investment_research.a.b.Name")

Usage:
    python scripts/migrate_module.py --move old.dotted.path new.dotted.path [--shim]
    python scripts/migrate_module.py --check old.dotted.path
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

PACKAGE = "investment_research"
REPO_ROOT = Path(__file__).resolve().parent.parent
SEARCH_ROOTS = ("src", "tests", "scripts")

SHIM_TEMPLATE = '''"""Backward-compatible import path for `{PACKAGE}.{new_dotted}`.

SHIM: introduced by the architecture restructure so this path keeps resolving
while callers migrate. Remove once no reference to `{PACKAGE}.{old_dotted}`
remains outside this file.

Attribute access is forwarded rather than re-exported by name, so the shim
cannot drift from the module it fronts — including for names that a star
import would skip.
"""

from typing import Any

from {PACKAGE} import {new_root} as _new_root  # noqa: F401

import importlib as _importlib

_target = _importlib.import_module("{PACKAGE}.{new_dotted}")


def __getattr__(name: str) -> Any:
    return getattr(_target, name)


def __dir__() -> list[str]:
    return dir(_target)
'''


def _module_path(dotted: str) -> Path:
    base = REPO_ROOT / "src" / PACKAGE
    candidate = base / (dotted.replace(".", "/") + ".py")
    if candidate.exists():
        return candidate
    package_init = base / dotted.replace(".", "/") / "__init__.py"
    if package_init.exists():
        return package_init
    raise SystemExit(f"module not found: {dotted}")


def _iter_files() -> list[Path]:
    files: list[Path] = []
    for root in SEARCH_ROOTS:
        for path in (REPO_ROOT / root).rglob("*.py"):
            if "__pycache__" not in path.parts:
                files.append(path)
    return sorted(files)


def references(dotted: str) -> dict[Path, int]:
    """Files referencing `PACKAGE.dotted`, with occurrence counts."""

    pattern = re.compile(rf"\b{re.escape(PACKAGE)}\.{re.escape(dotted)}\b")
    found: dict[Path, int] = {}
    for path in _iter_files():
        count = len(pattern.findall(path.read_text(encoding="utf-8")))
        if count:
            found[path] = count
    return found


def rewrite(old_dotted: str, new_dotted: str, *, skip: set[Path]) -> int:
    pattern = re.compile(rf"\b{re.escape(PACKAGE)}\.{re.escape(old_dotted)}\b")
    replacement = f"{PACKAGE}.{new_dotted}"
    changed = 0
    for path in _iter_files():
        if path in skip:
            continue
        text = path.read_text(encoding="utf-8")
        new_text = pattern.sub(replacement, text)
        if new_text != text:
            path.write_text(new_text, encoding="utf-8")
            changed += 1
    return changed


def move(old_dotted: str, new_dotted: str, *, shim: bool) -> None:
    source = _module_path(old_dotted)
    target = REPO_ROOT / "src" / PACKAGE / (new_dotted.replace(".", "/") + ".py")
    target.parent.mkdir(parents=True, exist_ok=True)

    # Ensure every intermediate package has an __init__.py.
    package_dir = target.parent
    base = REPO_ROOT / "src" / PACKAGE
    while package_dir != base:
        init = package_dir / "__init__.py"
        if not init.exists():
            init.write_text('"""Namespace package."""\n', encoding="utf-8")
            subprocess.run(["git", "add", str(init)], cwd=REPO_ROOT, check=True)
        package_dir = package_dir.parent

    subprocess.run(["git", "mv", str(source), str(target)], cwd=REPO_ROOT, check=True)

    skip: set[Path] = set()
    if shim:
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(
            SHIM_TEMPLATE.format(
                PACKAGE=PACKAGE,
                old_dotted=old_dotted,
                new_dotted=new_dotted,
                new_root=new_dotted.split(".")[0],
            ),
            encoding="utf-8",
        )
        skip.add(source)

    changed = rewrite(old_dotted, new_dotted, skip=skip)
    print(f"moved {old_dotted} -> {new_dotted}; rewrote {changed} file(s)")
    if shim:
        print(f"shim written at {source.relative_to(REPO_ROOT)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--move", nargs=2, metavar=("OLD", "NEW"))
    parser.add_argument("--check", metavar="DOTTED")
    parser.add_argument("--shim", action="store_true")
    args = parser.parse_args(argv)

    if args.check:
        found = references(args.check)
        total = sum(found.values())
        print(f"{total} reference(s) in {len(found)} file(s) to {PACKAGE}.{args.check}")
        for path, count in sorted(found.items()):
            print(f"  {count:3}  {path.relative_to(REPO_ROOT)}")
        return 0

    if args.move:
        move(args.move[0], args.move[1], shim=args.shim)
        return 0

    parser.error("one of --move or --check is required")
    return 2


if __name__ == "__main__":
    sys.exit(main())
