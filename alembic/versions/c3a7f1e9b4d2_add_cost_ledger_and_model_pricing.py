"""add cost_ledger and model_pricing tables

Revision ID: c3a7f1e9b4d2
Revises: 9f69cebe659f
Create Date: 2026-12-22 10:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c3a7f1e9b4d2'
down_revision: Union[str, Sequence[str], None] = '9f69cebe659f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'model_pricing',
        sa.Column('id', sa.Integer(), primary_key=True, nullable=False),
        sa.Column('model', sa.String(length=128), nullable=False),
        sa.Column('service', sa.String(length=64), nullable=False),
        sa.Column('price_per_input_token', sa.Numeric(18, 10), nullable=True),
        sa.Column('price_per_output_token', sa.Numeric(18, 10), nullable=True),
        sa.Column('price_per_call', sa.Numeric(18, 10), nullable=True),
        sa.Column(
            'effective_from',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column(
            'active',
            sa.Boolean(),
            server_default=sa.text('true'),
            nullable=False,
        ),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
    )
    op.create_index('ix_model_pricing_model', 'model_pricing', ['model'])
    op.create_index('ix_model_pricing_service', 'model_pricing', ['service'])
    op.create_index(
        'ix_model_pricing_model_service_active',
        'model_pricing',
        ['model', 'service', 'active'],
    )

    op.create_table(
        'cost_ledger',
        sa.Column('id', sa.Integer(), primary_key=True, nullable=False),
        sa.Column('pipeline_run_id', sa.String(length=64), nullable=True),
        sa.Column('morning_note_id', sa.String(length=64), nullable=True),
        sa.Column('ticker', sa.String(length=12), nullable=True),
        sa.Column('agent', sa.String(length=64), nullable=True),
        sa.Column('service', sa.String(length=64), nullable=False),
        sa.Column('model', sa.String(length=128), nullable=True),
        sa.Column('input_tokens', sa.Integer(), nullable=True),
        sa.Column('output_tokens', sa.Integer(), nullable=True),
        sa.Column('total_tokens', sa.Integer(), nullable=True),
        sa.Column('cost', sa.Numeric(18, 6), nullable=True),
        sa.Column(
            'status',
            sa.String(length=16),
            sa.CheckConstraint("status IN ('success', 'error')", name='ck_cost_ledger_status'),
            nullable=False,
        ),
        sa.Column('latency_ms', sa.Integer(), nullable=True),
        sa.Column('request_id', sa.String(length=128), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
    )
    op.create_index('ix_cost_ledger_pipeline_run_id', 'cost_ledger', ['pipeline_run_id'])
    op.create_index('ix_cost_ledger_morning_note_id', 'cost_ledger', ['morning_note_id'])
    op.create_index('ix_cost_ledger_ticker', 'cost_ledger', ['ticker'])
    op.create_index('ix_cost_ledger_agent', 'cost_ledger', ['agent'])
    op.create_index('ix_cost_ledger_service', 'cost_ledger', ['service'])
    op.create_index('ix_cost_ledger_model', 'cost_ledger', ['model'])
    op.create_index('ix_cost_ledger_created_at', 'cost_ledger', ['created_at'])
    op.create_index('ix_cost_ledger_ticker_created', 'cost_ledger', ['ticker', 'created_at'])

    # Seed placeholder NIM pricing (pending real NIM rate card; R$149/R$399 beta
    # prices remain estimates until cost per run is measured).
    op.bulk_insert(
        sa.table(
            'model_pricing',
            sa.column('model', sa.String),
            sa.column('service', sa.String),
            sa.column('price_per_input_token', sa.Numeric),
            sa.column('price_per_output_token', sa.Numeric),
            sa.column('price_per_call', sa.Numeric),
            sa.column('active', sa.Boolean),
        ),
        [
            {
                'model': 'openai/gpt-oss-20b',
                'service': 'nvidia_nim',
                'price_per_input_token': 0.00000015,
                'price_per_output_token': 0.00000060,
                'price_per_call': None,
                'active': True,
            },
            {
                'model': 'nvidia/nemotron-3-ultra',
                'service': 'nvidia_nim',
                'price_per_input_token': 0.00000100,
                'price_per_output_token': 0.00000400,
                'price_per_call': None,
                'active': True,
            },
        ],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_cost_ledger_ticker_created', table_name='cost_ledger')
    op.drop_index('ix_cost_ledger_created_at', table_name='cost_ledger')
    op.drop_index('ix_cost_ledger_model', table_name='cost_ledger')
    op.drop_index('ix_cost_ledger_service', table_name='cost_ledger')
    op.drop_index('ix_cost_ledger_agent', table_name='cost_ledger')
    op.drop_index('ix_cost_ledger_ticker', table_name='cost_ledger')
    op.drop_index('ix_cost_ledger_morning_note_id', table_name='cost_ledger')
    op.drop_index('ix_cost_ledger_pipeline_run_id', table_name='cost_ledger')
    op.drop_table('cost_ledger')

    op.drop_index('ix_model_pricing_model_service_active', table_name='model_pricing')
    op.drop_index('ix_model_pricing_service', table_name='model_pricing')
    op.drop_index('ix_model_pricing_model', table_name='model_pricing')
    op.drop_table('model_pricing')
