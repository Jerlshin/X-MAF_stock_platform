"""Every console script resolves, and the report CLI's flags are unchanged.

Script *names* are the contract; their module targets moved when the entry
points were collected under `interfaces/cli/`. A stale target in `pyproject.toml`
does not fail at install time — it fails the first time an operator runs the
command, which is the worst possible moment to find out.

The report CLI's flags are pinned by value because plan §14.1 freezes all 22 of
them, including the deprecated `--cache-only`. Renaming one silently breaks
every runbook and cron entry that uses it.
"""

from __future__ import annotations

import importlib
import tomllib
from pathlib import Path

import pytest

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"
SCRIPTS: dict[str, str] = tomllib.loads(PYPROJECT.read_text("utf-8"))["project"]["scripts"]

EXPECTED_SCRIPT_NAMES = {
    "investment-research",
    "investment-research-audit-panel",
    "investment-research-ownership",
    "investment-research-news",
    "investment-research-screener-import",
    "investment-research-india-data",
    "investment-research-india-provider",
    "investment-research-india-ops",
    "investment-research-regime",
    "investment-research-prepare-phase-panel",
    "investment-research-ownership-promotion",
}

# Every flag the report CLI accepts, as documented in the README.
EXPECTED_REPORT_CLI_FLAGS = {
    "--help",
    "-h",
    "--tickers",
    "--market",
    "--horizon",
    "--as-of-date",
    "--db-path",
    "--report-dir",
    "--refresh-data",
    "--cache-only",
    "--no-cache-fallback",
    "--no-macro",
    "--model-feature-panel",
    "--no-live-model-features",
    "--sentiment-lookback-days",
    "--llm-explanations",
    "--ollama-model",
    "--no-manifest",
    "--manifest-path",
    "--replay-manifest",
    "--no-label-stability",
    "--label-history-db",
    "--report-audience",
    "--enable-capital-returns",
    "--enable-valuation",
    "--enable-phase8-analysis",
    "--json",
}


def test_every_expected_script_is_registered() -> None:
    assert set(SCRIPTS) == EXPECTED_SCRIPT_NAMES


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_script_target_resolves_to_a_callable(name: str) -> None:
    module_path, _, attribute = SCRIPTS[name].partition(":")
    module = importlib.import_module(module_path)
    entry = getattr(module, attribute, None)
    assert callable(entry), f"{name} -> {SCRIPTS[name]} is not callable"


def test_research_tooling_is_not_routed_through_interfaces() -> None:
    """A research CLI must not put the training stack on the delivery path."""

    for name in ("investment-research-prepare-phase-panel", "investment-research-ownership-promotion"):
        assert SCRIPTS[name].startswith("investment_research.research.")


def test_report_cli_flags_are_unchanged() -> None:
    from investment_research.interfaces.cli.report import build_parser

    actual: set[str] = set()
    for action in build_parser()._actions:
        actual.update(action.option_strings)
    assert actual == EXPECTED_REPORT_CLI_FLAGS
