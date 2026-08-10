"""Add operational indexes for market-wide price scans.

Revision ID: 20260810_0002
Revises: 20260809_0001

``price_bars`` only carried its composite primary key on
``(symbol, interval, bar_at)``. That serves per-symbol history reads, but the
screener materializer, the post-close daily job, and every coverage check scan a
whole session or a date range across all symbols, and those had no usable index
across millions of rows.

``ix_price_bars_interval_bar_at`` covers market-wide date scans and date-range
sweeps. ``ix_price_bars_source_bar_at`` supports provenance and quality audits
that group by source over a period.
"""

from __future__ import annotations

from alembic import op


revision = "20260810_0002"
down_revision = "20260809_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_price_bars_interval_bar_at",
        "price_bars",
        ["interval", "bar_at"],
        unique=False,
    )
    op.create_index(
        "ix_price_bars_source_bar_at",
        "price_bars",
        ["source", "bar_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_price_bars_source_bar_at", table_name="price_bars")
    op.drop_index("ix_price_bars_interval_bar_at", table_name="price_bars")
