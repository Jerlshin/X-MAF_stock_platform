"""Pin the public surface the live_runner split had to preserve.

`run_live_pipeline()` is the convergence point for the CLI, the HTTP worker,
the release validators, and every library caller. Splitting the module it lived
in is only safe if its signature is untouched, so the signature is asserted
here by value rather than by review — a renamed or reordered parameter is a
breaking change for a caller this repository does not contain.

Completeness is asserted too. Phase 9 removed the compatibility shims, so what
must hold is no longer "the old path resolves" but the stronger claim that
nothing was lost in the split: every name the pre-split module exported still
exists, at exactly one place, and that place is the boundary responsible for
it. The pre-migration paths are asserted *gone*, because a shim that outlives
its migration keeps two spellings alive and lets a string patch bind nothing
while its test keeps passing.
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

# Every name the pre-split live_runner exported, mapped to the module that owns
# it now. The old path was removed in Phase 9, so what must hold is not that a
# shim resolves but that nothing was lost in the split: each name still exists,
# at exactly one place, and that place is the boundary responsible for it.
OWNED_NAMES: dict[str, tuple[str, ...]] = {
    "investment_research.pipeline.runner": (
        "run_live_pipeline",
        "LivePipelineResult",
    ),
    "investment_research.pipeline.assembly.config": ("RunRequest", "ResolvedRun"),
    "investment_research.pipeline.assembly.inputs": (
        "prepare_india_coverage",
        "load_fundamental_snapshots",
        "load_regime_market_data",
    ),
    "investment_research.pipeline.assembly.model_features": (
        "load_model_feature_frame",
        "resolve_model_feature_frame",
        "default_model_feature_panel_for_market",
        "ModelFeatureResolution",
    ),
    "investment_research.pipeline.assembly.ownership": ("load_ownership_overlays",),
    "investment_research.pipeline.assembly.artifacts": (
        "make_run_id",
        "write_markdown_report",
        "write_pdf_report",
    ),
    "investment_research.data.ingestion.ownership_refresh": (
        "refresh_india_ownership_data",
    ),
    "investment_research.data.reference.ticker_catalog": (
        "available_us_tickers",
        "available_india_tickers",
        "available_market_tickers",
    ),
    "investment_research.data.reference.company_names": ("COMPANY_NAME_OVERRIDES",),
    "investment_research.data.reference.universes": ("DEFAULT_TICKERS", "US_TICKERS"),
    "investment_research.contracts.market": ("parse_tickers", "normalize_market"),
    "investment_research.platform.settings.runtime": (
        "DEFAULT_DB_PATH",
        "DEFAULT_OWNERSHIP_DB_PATH",
        "DEFAULT_REPORT_DIR",
        "DEFAULT_INDIA_MODEL_FEATURE_PANEL",
        "DEFAULT_US_MODEL_FEATURE_PANEL",
        "DEFAULT_MODEL_FEATURE_PANELS",
    ),
}

# Defaults that resolve to an absolute path from the deployment root, so their
# value differs per checkout. `...` above means "unchanged and non-empty".
PATH_DEFAULTS = frozenset(
    {"db_path", "ownership_db_path", "screener_import_db_path", "report_dir"}
)

REMOVED_LEGACY_MODULES = (
    "investment_research.orchestration.live_runner",
    "investment_research.orchestration.run_manifest",
    "investment_research.orchestration.graph",
    "investment_research.orchestration.reports.retail_view",
    "investment_research.cli",
    "investment_research.data.fundamental.datasetBuilder",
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


@pytest.mark.parametrize(
    ("module", "name"),
    [(module, name) for module, names in OWNED_NAMES.items() for name in names],
)
def test_every_split_name_still_exists_at_its_new_home(module: str, name: str) -> None:
    """Nothing was dropped when the composition root was split seven ways."""

    import importlib

    assert getattr(importlib.import_module(module), name) is not None


@pytest.mark.parametrize("module", REMOVED_LEGACY_MODULES)
def test_pre_migration_module_paths_are_gone(module: str) -> None:
    """Phase 9 removed the compatibility shims; they must not creep back.

    A shim that outlives its migration is worse than no shim: it keeps two
    spellings alive, and a `patch("<old path>.name")` against one of them binds
    nothing while the test keeps passing.
    """

    import importlib

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module)


def test_the_documented_asgi_path_still_resolves() -> None:
    """`uvicorn investment_research.api:app` is documented, so it is not a shim.

    It is a stable alias for the delivery surface and is deliberately retained;
    plan §14.6 lists the permitted breaking changes and this is not one.
    """

    from investment_research import api
    from investment_research.interfaces.http.app import app

    assert api.app is app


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
