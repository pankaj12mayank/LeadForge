"""Stripe checkout URL on payments

Revision ID: a6b7c8d9e0f1
Revises: f5a6b7c8d9e0
Create Date: 2026-11-28 16:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'a6b7c8d9e0f1'
down_revision = 'f5a6b7c8d9e0'
branch_labels = None
depends_on = None


def upgrade():
    # Stripe Checkout returns a hosted URL that the user must be redirected to.
    op.add_column('payments', sa.Column('checkout_url', sa.String(length=1024), nullable=True))


def downgrade():
    op.drop_column('payments', 'checkout_url')
