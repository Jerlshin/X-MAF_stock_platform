from __future__ import annotations

from pathlib import Path

import pytest

from investment_research.platform.settings.india_provider import load_india_data_settings
from investment_research.platform.settings.storage import load_storage_settings


def test_storage_path_is_absolute_and_relative_to_worktree(tmp_path: Path) -> None:
    settings = load_storage_settings(
        {
            "INDIA_DATA_DB_PATH": "runtime/cache/custom-india.sqlite",
            "INDIA_RAW_PAYLOAD_ROOT": "runtime/raw/india",
        },
        worktree_root=tmp_path,
    )

    assert settings.sqlite_path == (tmp_path / "runtime/cache/custom-india.sqlite").resolve()
    assert settings.raw_payload_root == (tmp_path / "runtime/raw/india").resolve()
    assert settings.database_url.endswith("/runtime/cache/custom-india.sqlite")


def test_full_database_url_has_precedence_and_is_secret_safe(tmp_path: Path) -> None:
    settings = load_storage_settings(
        {
            "STOCKSTART_DB_URL": "postgresql+psycopg://user:secret@db/stockstart",
            "INDIA_DATA_DB_PATH": "ignored.sqlite",
        },
        worktree_root=tmp_path,
    )

    assert settings.sqlite_path is None
    assert not settings.is_sqlite
    assert "secret" not in repr(settings)


def test_relative_sqlite_database_url_is_rejected() -> None:
    with pytest.raises(ValueError, match="absolute"):
        load_storage_settings({"STOCKSTART_DB_URL": "sqlite+pysqlite:///relative.sqlite"})


def test_indianapi_settings_are_disabled_by_default_and_redact_key() -> None:
    settings = load_india_data_settings({"INDIAN_API_KEY": "do-not-print"})

    assert not settings.indian_api_available
    assert settings.indian_api_base_url == "https://dev.indianapi.in"
    assert "do-not-print" not in repr(settings)


def test_indianapi_settings_validate_batch_budget_and_https() -> None:
    enabled = load_india_data_settings(
        {
            "INDIAN_API_KEY": "test-key",
            "INVESTMENT_RESEARCH_ENABLE_INDIANAPI": "true",
            "INDIAN_API_BATCH_SIZE": "25",
            "INDIAN_API_DAILY_REQUEST_BUDGET": "100",
        }
    )
    assert enabled.indian_api_available
    assert enabled.batch_size == 25
    assert enabled.daily_request_budget == 100

    with pytest.raises(ValueError, match="HTTPS"):
        load_india_data_settings({"INDIAN_API_BASE_URL": "http://example.test"})
