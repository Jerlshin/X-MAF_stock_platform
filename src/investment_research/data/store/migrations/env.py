"""Alembic environment using the same URL resolver as runtime workers."""

from __future__ import annotations

from dataclasses import replace
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from investment_research.platform.settings.storage import load_storage_settings
from investment_research.data.store.base import Base
from investment_research.data.store import models as _models  # noqa: F401


config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = load_storage_settings()
database_url_override = config.attributes.get("database_url")
if database_url_override:
    settings = replace(settings, database_url=str(database_url_override), sqlite_path=None)
config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=settings.is_sqlite,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        if settings.is_sqlite:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            connection.exec_driver_sql(f"PRAGMA busy_timeout={settings.sqlite_busy_timeout_ms}")
            connection.exec_driver_sql("PRAGMA synchronous=NORMAL")
            # SQLAlchemy 2 starts a transaction for exec_driver_sql calls.
            # End that implicit PRAGMA transaction before Alembic opens its
            # migration transaction, or SQLite will retain the DDL while
            # rolling back the alembic_version row on connection close.
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=settings.is_sqlite,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
