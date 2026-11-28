"""Add plan_id to payments so plan purchases bind directly to plans.

Revision ID: b7c8d9e0f1a2
Revises: a6b7c8d9e0f1
Create Date: 2026-11-28 18:45:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'b7c8d9e0f1a2'
down_revision = 'a6b7c8d9e0f1'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('payments', sa.Column('plan_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        'fk_payments_plan_id', 'payments', 'plans', ['plan_id'], ['id'], ondelete='SET NULL'
    )
    op.create_index('ix_payments_plan_id', 'payments', ['plan_id'])


def downgrade():
    op.drop_index('ix_payments_plan_id', table_name='payments')
    op.drop_constraint('fk_payments_plan_id', 'payments', type_='foreignkey')
    op.drop_column('payments', 'plan_id')
