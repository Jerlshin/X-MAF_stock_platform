"""Add normalized company, evidence, index, and screener tables.

Revision ID: 20260811_0003
Revises: 20260810_0002
"""

from __future__ import annotations

from alembic import op

from investment_research.data.store.models.domain import (
    AnalystSnapshot,
    Announcement,
    CompanyDocument,
    CompanySnapshot,
    CorporateAction,
    CreditRating,
    FinancialPeriod,
    IndexLevel,
    MarketMover,
    ScreenerSnapshot,
    ShareholdingPattern,
    Transcript,
)


revision = "20260811_0003"
down_revision = "20260810_0002"
branch_labels = None
depends_on = None


TABLES = (
    IndexLevel.__table__,
    CompanySnapshot.__table__,
    FinancialPeriod.__table__,
    ShareholdingPattern.__table__,
    CorporateAction.__table__,
    Announcement.__table__,
    CreditRating.__table__,
    CompanyDocument.__table__,
    Transcript.__table__,
    AnalystSnapshot.__table__,
    MarketMover.__table__,
    ScreenerSnapshot.__table__,
)


def upgrade() -> None:
    bind = op.get_bind()
    for table in TABLES:
        table.create(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    for table in reversed(TABLES):
        table.drop(bind, checkfirst=True)
