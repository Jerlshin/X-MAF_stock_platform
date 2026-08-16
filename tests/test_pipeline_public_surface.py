"""Pin the public surface the live_runner split had to preserve.

`run_live_pipeline()` is the convergence point for the CLI, the HTTP worker,
the release validators, and every library caller. Splitting the module it lived
in is only safe if its signature is untouched, so the signature is asserted
here by value rather than by review — a renamed or reordered parameter is a
breaking change for a caller this repository does not contain.

The old import path is asserted too. `orchestration/live_runner` is a shim
scheduled for removal in Phase 9, and until then it must resolve every name it
used to export, from whichever successor module now owns it.
"""

from __future__ import annotations

import inspect

import pytest

from investment_research.pipeline.runner import run_live_pipeline

# Name, kind, and default for every parameter, in order. Taken from the
# signature as it stood before the split.
EXPECTED_SIGNATURE: tuple[tuple[str, str, object], ...] = (
    ("tickers", "POSITIONAL_OR_KEYWORD", inspect.Parameter.empty),
    ("market", "KEYWORD_ONLY", "US"),
    ("horizon", "KEYWORD_ONLY", "long_term"),
    ("as_of_date", "KEYWORD_ONLY", None),
    ("db_path", "KEYWORD_ONLY", ...),
    ("ownership_db_path", "KEYWORD_ONLY", ...),
    ("screener_import_db_path", "KEYWORD_ONLY", ...),
    ("report_dir", "KEYWORD_ONLY", ...),
    ("refresh_data", "KEYWORD_ONLY", False),
    ("allow_cache_fallback", "KEYWORD_ONLY", True),
    ("include_macro", "KEYWORD_ONLY", True),
    ("model_feature_panel", "KEYWORD_ONLY", None),
    ("use_live_model_features", "KEYWORD_ONLY", True),
    ("sentiment_lookback_days", "KEYWORD_ONLY", 7),
    ("enable_llm_explanations", "KEYWORD_ONLY", False),
    ("ollama_model", "KEYWORD_ONLY", None),
    ("save_report", "KEYWORD_ONLY", True),
    ("save_manifest_snapshot", "KEYWORD_ONLY", True),
    ("manifest_path", "KEYWORD_ONLY", None),
    ("replay_manifest", "KEYWORD_ONLY", None),
    ("strict_replay", "KEYWORD_ONLY", True),
    ("enable_label_stability", "KEYWORD_ONLY", True),
    ("label_history_db_path", "KEYWORD_ONLY", None),
    ("material_events", "KEYWORD_ONLY", None),
    ("report_audience", "KEYWORD_ONLY", "retail"),
    ("enable_capital_returns", "KEYWORD_ONLY", False),
    ("enable_valuation", "KEYWORD_ONLY", False),
    ("enable_phase8_analysis", "KEYWORD_ONLY", False),
    ("india_coordinator", "KEYWORD_ONLY", None),
)

# Every name the old module exported that something outside it referenced.
SHIM_NAMES = (
    "run_live_pipeline",
    "LivePipelineResult",
    "prepare_india_coverage",
    "parse_tickers",
    "normalize_market",
    "load_fundamental_snapshots",
    "load_regime_market_data",
    "load_model_feature_frame",
    "resolve_model_feature_frame",
    "default_model_feature_panel_for_market",
    "ModelFeatureResolution",
    "load_ownership_overlays",
    "refresh_india_ownership_data",
    "available_us_tickers",
    "available_india_tickers",
    "available_market_tickers",
    "DEFAULT_DB_PATH",
    "DEFAULT_OWNERSHIP_DB_PATH",
    "DEFAULT_REPORT_DIR",
    "DEFAULT_TICKERS",
    "DEFAULT_INDIA_MODEL_FEATURE_PANEL",
    "DEFAULT_US_MODEL_FEATURE_PANEL",
    "DEFAULT_MODEL_FEATURE_PANELS",
    "COMPANY_NAME_OVERRIDES",
)


# Defaults that resolve to an absolute path from the deployment root, so their
# value differs per checkout. `...` above means "unchanged and non-empty".
PATH_DEFAULTS = frozenset(
    {"db_path", "ownership_db_path", "screener_import_db_path", "report_dir"}
)


def test_run_live_pipeline_signature_is_unchanged() -> None:
    parameters = list(inspect.signature(run_live_pipeline).parameters.values())
    actual = tuple(
        (
            parameter.name,
            parameter.kind.name,
            ... if parameter.name in PATH_DEFAULTS else parameter.default,
        )
        for parameter in parameters
    )
    for parameter in parameters:
        if parameter.name in PATH_DEFAULTS:
            assert str(parameter.default), f"{parameter.name} lost its default"
    assert actual == EXPECTED_SIGNATURE, (
        "run_live_pipeline's signature changed. It is the public entry point "
        "for the CLI, the HTTP API, and library callers; a structural change "
        "must not alter it."
    )


@pytest.mark.parametrize("name", SHIM_NAMES)
def test_legacy_live_runner_path_still_resolves(name: str) -> None:
    """The Phase 9 shim fronts seven successors and must cover all of them."""

    from investment_research.orchestration import live_runner

    assert getattr(live_runner, name) is not None


def test_legacy_live_runner_path_rejects_unknown_names() -> None:
    """A forwarding shim must still raise AttributeError for a real typo."""

    from investment_research.orchestration import live_runner

    with pytest.raises(AttributeError):
        live_runner.definitely_not_a_real_name


def test_run_request_defaults_match_the_public_signature() -> None:
    """RunRequest is the internal form of the signature; the two must agree."""

    from investment_research.pipeline.assembly.config import RunRequest

    signature = inspect.signature(run_live_pipeline).parameters
    request_fields = inspect.signature(RunRequest).parameters
    assert set(signature) == set(request_fields)
    for name, parameter in signature.items():
        if parameter.default is inspect.Parameter.empty:
            continue
        assert request_fields[name].default == parameter.default, name
