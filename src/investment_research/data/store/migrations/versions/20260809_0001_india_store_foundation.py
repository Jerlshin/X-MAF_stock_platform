"""Create the India ingestion market-data and operations foundation.

Revision ID: 20260809_0001
Revises: none
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260809_0001"
down_revision = None
branch_labels = None
depends_on = None


def _provenance_columns() -> list[sa.Column]:
    return [
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("source_record_id", sa.String(256)),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("raw_payload_id", sa.String(36)),
        sa.Column("parser_version", sa.String(64), nullable=False),
        sa.Column("parse_warnings", sa.JSON(), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "symbols",
        sa.Column("symbol", sa.String(64), primary_key=True),
        sa.Column("exchange", sa.String(16), nullable=False),
        sa.Column("nse_symbol", sa.String(64), nullable=False, unique=True),
        sa.Column("bse_code", sa.String(32), unique=True),
        sa.Column("isin", sa.String(16), unique=True),
        sa.Column("indian_api_id", sa.String(128), unique=True),
        sa.Column("company_name", sa.String(256)),
        sa.Column("aliases", sa.JSON(), nullable=False),
        sa.Column("sector", sa.String(128)),
        sa.Column("industry", sa.String(128)),
        sa.Column("active_from", sa.Date()),
        sa.Column("active_to", sa.Date()),
        sa.Column("is_active", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "raw_payloads",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("endpoint", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("response_hash", sa.String(64), nullable=False),
        sa.Column("response_path", sa.String(512), nullable=False),
        sa.Column("content_type", sa.String(128)),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.String(64), nullable=False),
        sa.Column("response_headers", sa.JSON(), nullable=False),
        sa.UniqueConstraint("provider", "endpoint", "request_hash", "response_hash"),
    )
    op.create_index("ix_raw_payloads_response_hash", "raw_payloads", ["response_hash"])

    op.create_table(
        "price_bars",
        sa.Column("symbol", sa.String(64), sa.ForeignKey("symbols.symbol"), primary_key=True),
        sa.Column("interval", sa.String(16), primary_key=True),
        sa.Column("bar_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("open", sa.Float(), nullable=False),
        sa.Column("high", sa.Float(), nullable=False),
        sa.Column("low", sa.Float(), nullable=False),
        sa.Column("close", sa.Float(), nullable=False),
        sa.Column("previous_close", sa.Float()),
        sa.Column("adjusted_open", sa.Float()),
        sa.Column("adjusted_high", sa.Float()),
        sa.Column("adjusted_low", sa.Float()),
        sa.Column("adjusted_close", sa.Float()),
        sa.Column("volume", sa.Float()),
        sa.Column("turnover", sa.Float()),
        sa.Column("delivery_quantity", sa.Float()),
        sa.Column("delivery_percent", sa.Float()),
        sa.Column("ohlc_source_rank", sa.Integer(), nullable=False),
        sa.Column("volume_source_rank", sa.Integer(), nullable=False),
        sa.Column("delivery_source_rank", sa.Integer(), nullable=False),
        sa.Column("is_provisional", sa.Boolean(), nullable=False),
        sa.Column("quality_flags", sa.JSON(), nullable=False),
        *_provenance_columns(),
    )
    op.create_table(
        "live_quotes",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("symbol", sa.String(64), sa.ForeignKey("symbols.symbol"), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_timestamp", sa.DateTime(timezone=True)),
        sa.Column("open", sa.Float()),
        sa.Column("high", sa.Float()),
        sa.Column("low", sa.Float()),
        sa.Column("provider_close", sa.Float()),
        sa.Column("ltp", sa.Float()),
        sa.Column("change", sa.Float()),
        sa.Column("change_percent", sa.Float()),
        sa.Column("volume", sa.Float()),
        sa.Column("depth", sa.JSON(), nullable=False),
        *_provenance_columns(),
        sa.UniqueConstraint("symbol", "observed_at", "source"),
    )
    op.create_index("ix_live_quotes_symbol", "live_quotes", ["symbol"])
    op.create_index("ix_live_quotes_observed_at", "live_quotes", ["observed_at"])
    op.create_table(
        "historical_series",
        sa.Column("symbol", sa.String(64), sa.ForeignKey("symbols.symbol"), primary_key=True),
        sa.Column("metric", sa.String(64), primary_key=True),
        sa.Column("observation_date", sa.Date(), primary_key=True),
        sa.Column("value", sa.Float()),
        sa.Column("frequency", sa.String(16), nullable=False),
        sa.Column("unit", sa.String(32)),
        *_provenance_columns(),
    )
    op.create_table(
        "fetch_watermarks",
        sa.Column("provider", sa.String(64), primary_key=True),
        sa.Column("endpoint", sa.String(128), primary_key=True),
        sa.Column("scope_key", sa.String(256), primary_key=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("last_complete_at", sa.DateTime(timezone=True)),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
    )
    op.create_table(
        "fetch_log",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("endpoint", sa.String(128), nullable=False),
        sa.Column("scope_key", sa.String(256), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("returned_count", sa.Integer(), nullable=False),
        sa.Column("accepted_count", sa.Integer(), nullable=False),
        sa.Column("provider_calls", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("raw_payload_id", sa.String(36)),
    )
    op.create_index("ix_fetch_log_provider", "fetch_log", ["provider"])
    op.create_table(
        "provider_usage",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("endpoint", sa.String(128)),
        sa.Column("usage_total", sa.Integer()),
        sa.Column("request_delta", sa.Integer()),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    op.create_index("ix_provider_usage_provider", "provider_usage", ["provider"])
    op.create_table(
        "ingestion_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("mode", sa.String(32), nullable=False),
        sa.Column("requested_symbols", sa.JSON(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("provider_calls", sa.Integer(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
    )
    op.create_table(
        "ingestion_leases",
        sa.Column("name", sa.String(128), primary_key=True),
        sa.Column("holder_id", sa.String(128), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ingestion_leases_expires_at", "ingestion_leases", ["expires_at"])
    op.create_table(
        "quality_audits",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("symbol", sa.String(64)),
        sa.Column("dataset", sa.String(64), nullable=False),
        sa.Column("invariant", sa.String(128), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("decision", sa.String(32), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
    )
    op.create_index("ix_quality_audits_symbol", "quality_audits", ["symbol"])
    op.create_table(
        "schema_versions",
        sa.Column("component", sa.String(128), primary_key=True),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("schema_versions")
    op.drop_index("ix_quality_audits_symbol", table_name="quality_audits")
    op.drop_table("quality_audits")
    op.drop_index("ix_ingestion_leases_expires_at", table_name="ingestion_leases")
    op.drop_table("ingestion_leases")
    op.drop_table("ingestion_runs")
    op.drop_index("ix_provider_usage_provider", table_name="provider_usage")
    op.drop_table("provider_usage")
    op.drop_index("ix_fetch_log_provider", table_name="fetch_log")
    op.drop_table("fetch_log")
    op.drop_table("fetch_watermarks")
    op.drop_table("historical_series")
    op.drop_index("ix_live_quotes_observed_at", table_name="live_quotes")
    op.drop_index("ix_live_quotes_symbol", table_name="live_quotes")
    op.drop_table("live_quotes")
    op.drop_table("price_bars")
    op.drop_index("ix_raw_payloads_response_hash", table_name="raw_payloads")
    op.drop_table("raw_payloads")
    op.drop_table("symbols")
