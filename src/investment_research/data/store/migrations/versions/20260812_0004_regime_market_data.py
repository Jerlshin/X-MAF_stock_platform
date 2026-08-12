"""Add normalized India regime index bars and macro observations.

Revision ID: 20260812_0004
Revises: 20260811_0003
"""

from __future__ import annotations

from alembic import op

from investment_research.data.store.models.domain import IndexBar, MacroObservation


revision = "20260812_0004"
down_revision = "20260811_0003"
branch_labels = None
depends_on = None

TABLES = (IndexBar.__table__, MacroObservation.__table__)


def upgrade() -> None:
    bind = op.get_bind()
    for table in TABLES:
        table.create(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    for table in reversed(TABLES):
        table.drop(bind, checkfirst=True)
