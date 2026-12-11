"""findings: root cause shared by the affected items (site template, platform title suffix, sitemap host)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("findings", sa.Column("root_cause", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("findings", "root_cause")
