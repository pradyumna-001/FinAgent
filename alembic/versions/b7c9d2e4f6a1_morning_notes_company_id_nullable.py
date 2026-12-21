"""Make morning_notes.company_id nullable for multi-ticker portfolio notes.

A portfolio morning note covers many tickers and has no single company;
the worker already created such notes without a company, which violated
the original NOT NULL constraint. Single-company notes keep the FK.

Revision ID: b7c9d2e4f6a1
Revises: f0441d16fcdb
Create Date: 2026-12-21
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "b7c9d2e4f6a1"
down_revision: Union[str, Sequence[str], None] = "f0441d16fcdb"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "morning_notes",
        "company_id",
        existing_type=sa.Integer(),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "morning_notes",
        "company_id",
        existing_type=sa.Integer(),
        nullable=False,
    )
