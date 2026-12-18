"""extract current_setting('app.manager_id') cast into app.current_manager_id() helper

Revision ID: f0441d16fcdb
Revises: 9f69cebe659f
Create Date: 2026-12-18 08:00:00.000000

Issue #50: six RLS policies repeated the cast
current_setting('app.manager_id', true)::int inline (12 copies across
USING/WITH CHECK). This migration creates app.current_manager_id() with
the exact same body and rewrites every policy to call it, so a future
GUC rename touches one function instead of every policy expression.

Behavior is identical: the helper body is the same expression, including
the deny-via-cast-error behavior when the GUC is unset or non-numeric
(current_setting(..., true) yields '' for an unset custom GUC, and
''::int raises). SECURITY INVOKER (the default) is sufficient and safer:
the GUC is per-session, so the function must read the caller's setting.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "f0441d16fcdb"
down_revision: Union[str, Sequence[str], None] = "9f69cebe659f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# (policy, table, USING expression, WITH CHECK expression)
_POLICIES_HELPER = [
    (
        "morning_notes_manager_isolation",
        "morning_notes",
        "manager_id = app.current_manager_id()",
        "manager_id = app.current_manager_id()",
    ),
    (
        "portfolios_manager_isolation",
        "portfolios",
        "manager_id = app.current_manager_id()",
        "manager_id = app.current_manager_id()",
    ),
    (
        "portfolio_holdings_via_portfolio",
        "portfolio_holdings",
        "EXISTS (SELECT 1 FROM portfolios p "
        "WHERE p.id = portfolio_holdings.portfolio_id "
        "AND p.manager_id = app.current_manager_id())",
        "EXISTS (SELECT 1 FROM portfolios p "
        "WHERE p.id = portfolio_holdings.portfolio_id "
        "AND p.manager_id = app.current_manager_id())",
    ),
    (
        "recommendations_via_morning_note",
        "recommendations",
        "EXISTS (SELECT 1 FROM morning_notes mn "
        "WHERE mn.id = recommendations.morning_note_id "
        "AND mn.manager_id = app.current_manager_id())",
        "EXISTS (SELECT 1 FROM morning_notes mn "
        "WHERE mn.id = recommendations.morning_note_id "
        "AND mn.manager_id = app.current_manager_id())",
    ),
    (
        "feedbacks_manager_isolation",
        "feedbacks",
        "manager_id = app.current_manager_id()",
        "manager_id = app.current_manager_id()",
    ),
    (
        "managers_manager_isolation",
        "managers",
        "id = app.current_manager_id()",
        "id = app.current_manager_id()",
    ),
]

_CAST = "current_setting('app.manager_id', true)::int"
_POLICIES_INLINE = [
    (policy, table, using.replace("app.current_manager_id()", _CAST),
     check.replace("app.current_manager_id()", _CAST))
    for policy, table, using, check in _POLICIES_HELPER
]


def _alter_policies(policies: list[tuple[str, str, str, str]]) -> None:
    for policy, table, using, check in policies:
        op.execute(
            f"ALTER POLICY {policy} ON {table} "
            f"USING ({using}) WITH CHECK ({check})"
        )


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS app")
    op.execute(
        "CREATE OR REPLACE FUNCTION app.current_manager_id() RETURNS int "
        "LANGUAGE sql STABLE PARALLEL SAFE AS $$ "
        "SELECT current_setting('app.manager_id', true)::int $$"
    )
    # Policies evaluate as the querying role; both app roles need to
    # resolve and execute the helper (EXECUTE defaults to PUBLIC, but
    # schema USAGE does not).
    op.execute("GRANT USAGE ON SCHEMA app TO finagent_app")
    op.execute("GRANT USAGE ON SCHEMA app TO finagent_app_admin")
    op.execute(
        "GRANT EXECUTE ON FUNCTION app.current_manager_id() "
        "TO finagent_app, finagent_app_admin"
    )

    _alter_policies(_POLICIES_HELPER)


def downgrade() -> None:
    _alter_policies(_POLICIES_INLINE)

    op.execute("DROP FUNCTION IF EXISTS app.current_manager_id()")
    op.execute("DROP SCHEMA IF EXISTS app")
