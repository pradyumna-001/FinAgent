"""add manager isolation RLS and admin bypass role

Revision ID: 1a2b3c4d5e6f
Revises: e7b9d374a149
Create Date: 2026-12-01 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '1a2b3c4d5e6f'
down_revision: Union[str, Sequence[str], None] = 'e7b9d374a149'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = [
    "managers",
    "companies",
    "portfolios",
    "portfolio_holdings",
    "morning_notes",
    "recommendations",
]


def upgrade() -> None:
    """Upgrade schema."""
    # Create admin role that bypasses RLS for onboarding operations
    op.execute(
        "CREATE ROLE finagent_app_admin "
        "NOSUPERUSER BYPASSRLS LOGIN"
    )

    # Grant usage on public schema
    op.execute("GRANT USAGE ON SCHEMA public TO finagent_app_admin")

    # Grant DML privileges on all application tables
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO finagent_app_admin")

    # Grant usage on sequences for auto-increment columns
    op.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO finagent_app_admin")

    # Replace permissive managers_all_visible with manager-isolation policy
    op.execute("DROP POLICY IF EXISTS managers_all_visible ON managers")
    op.execute(
        "CREATE POLICY managers_manager_isolation "
        "ON managers "
        "FOR ALL "
        "USING (id = current_setting('app.manager_id', true)::int) "
        "WITH CHECK (id = current_setting('app.manager_id', true)::int)"
    )


def downgrade() -> None:
    """Downgrade schema."""
    # Restore permissive managers_all_visible policy
    op.execute("DROP POLICY IF EXISTS managers_manager_isolation ON managers")
    op.execute(
        "CREATE POLICY managers_all_visible "
        "ON managers "
        "FOR ALL "
        "USING (true) "
        "WITH CHECK (true)"
    )

    # Revoke all privileges before dropping the admin role
    for table in TABLES:
        op.execute(f"REVOKE ALL ON {table} FROM finagent_app_admin")

    op.execute("REVOKE USAGE ON ALL SEQUENCES IN SCHEMA public FROM finagent_app_admin")
    op.execute("REVOKE USAGE ON SCHEMA public FROM finagent_app_admin")

    # Drop the admin role
    op.execute("DROP ROLE IF EXISTS finagent_app_admin")
