"""findings: sample size for checks that analyse a subset of pages

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-29
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("findings", sa.Column("sample", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("findings", "sample")
