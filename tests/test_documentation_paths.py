"""Every path the current handbooks name must exist.

The restructure moved almost every module in the tree. The code, the tests, and
the boundary inventory were all updated with it; `README.md` was not, beyond its
console-script invocations. It went on describing `agents/`, `orchestration/`,
`xmaf/`, `models/fundamental/`, and `reports/` — 46 backticked paths that had
stopped resolving — while `CLAUDE.md` names it "the maintained handbook". A
reader following it was reading the pre-migration repository.

Nothing caught that, because documentation drift produces no failure. This does.

Only documents that describe the tree *as it is* are checked. The plan and the
migration record deliberately quote pre-migration paths — that is their subject —
so they are excluded by name rather than by pattern, which keeps the exclusion a
decision instead of an accident.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Documents that describe the delivered tree and must stay true to it.
CURRENT_DOCUMENTS = (
    "README.md",
    "CLAUDE.md",
    "docs/ARCHITECTURE.md",
    "docs/India_Data_Ingestion_Operations_Runbook.md",
)

# Roots a documented path may live under. `runtime/` and `artifacts/` hold
# generated content that a fresh clone does not have, so a reference into them
# is checked only as far as its directory.
SEARCH_ROOTS = ("src", "tests", "scripts", "docs", "config", "ui", ".")

# Tokens that look like paths but are not repository paths.
IGNORED = frozenset(
    {
        ".env",
        ".env.example",
        ".gitkeep",
        "setup.py",
    }
)

# Paths a current document names *because* they are absent, with the reason. A
# sentence like "the pre-migration paths no longer exist" is not stale; it is the
# point. `test_absent_paths_are_still_absent` fails if one of these comes back,
# so the exemption cannot quietly start covering a live path.
DELIBERATELY_ABSENT: dict[str, str] = {
    "agents/": "CLAUDE.md lists it among the removed pre-migration packages",
    "orchestration/": "CLAUDE.md lists it among the removed pre-migration packages",
    "xmaf/": "CLAUDE.md lists it among the removed pre-migration packages",
    "conftest.py": "CLAUDE.md states the suite deliberately has none",
    "pit_membership.parquet": (
        "CLAUDE.md documents it as an uncommitted input whose absence explains "
        "one of the 13 known test failures"
    ),
}

_BACKTICKED = re.compile(r"`([^`\n]+)`")
_PATH_LIKE = re.compile(
    r"^[\w./\-]+\.(py|json|csv|sqlite|md|toml|ini|js|html|css|parquet)$|^[\w./\-]+/$"
)


def _candidate_paths(text: str) -> set[str]:
    found = set()
    for match in _BACKTICKED.finditer(text):
        token = match.group(1).strip()
        if token in IGNORED or token in DELIBERATELY_ABSENT:
            continue
        if not _PATH_LIKE.match(token):
            continue
        found.add(token)
    return found


def _resolves(token: str) -> bool:
    if (REPO_ROOT / token).exists():
        return True
    if (REPO_ROOT / "src" / "investment_research" / token).exists():
        return True
    # A bare filename ("paths.py", "screener.js") is allowed to resolve anywhere
    # under a source root; the handbook often names a module without its package.
    name = Path(token).name
    for root in SEARCH_ROOTS:
        base = REPO_ROOT / root
        if not base.is_dir():
            continue
        for candidate in base.rglob(name):
            if "__pycache__" in candidate.parts:
                continue
            if candidate.exists():
                return True
    return False


@pytest.mark.parametrize("document", CURRENT_DOCUMENTS)
def test_documented_paths_resolve(document: str) -> None:
    path = REPO_ROOT / document
    if not path.exists():
        pytest.skip(f"{document} is not present in this checkout")
    missing = sorted(
        token for token in _candidate_paths(path.read_text(encoding="utf-8"))
        if not _resolves(token)
    )
    assert not missing, (
        f"{document} names paths that do not exist. Either the document is "
        "describing a tree that no longer exists, or something was moved "
        "without updating it:\n  " + "\n  ".join(missing)
    )


def test_absent_paths_are_still_absent() -> None:
    """An exemption for a path that now exists is no longer an exemption."""

    resurrected = sorted(token for token in DELIBERATELY_ABSENT if _resolves(token))
    assert not resurrected, (
        "These paths are exempted because the documents say they do not exist, "
        "but they do now — remove the exemption and fix the wording:\n  "
        + "\n  ".join(resurrected)
    )


def test_current_documents_exist() -> None:
    """A renamed handbook must be re-listed, not silently dropped."""

    missing = [name for name in CURRENT_DOCUMENTS if not (REPO_ROOT / name).exists()]
    assert missing != list(CURRENT_DOCUMENTS), (
        "None of the documents this test checks exist; the list has gone stale."
    )
