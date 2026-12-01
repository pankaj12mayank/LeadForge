"""Publish one canonical plan catalog and hide the legacy Pro plan.

Revision ID: m6n7o8p9q0r1
Revises: l5m6n7o8p9q0
Create Date: 2026-12-01
"""
from alembic import op
import sqlalchemy as sa

revision = 'm6n7o8p9q0r1'
down_revision = 'l5m6n7o8p9q0'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'plans',
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        'plans',
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
    )

    # Keep historical Pro subscriptions and payments intact, but never show the
    # duplicate plan in admin, pricing, portal, SEO, or new checkout flows.
    op.execute(
        "UPDATE plans SET is_active = false, sort_order = 99 "
        "WHERE code = 'pro'"
    )

    # Explicit display order. Enterprise is custom-priced, so it must not sort
    # first just because its mirror price is zero.
    op.execute(
        "UPDATE plans SET is_active = true, sort_order = CASE code "
        "WHEN 'starter' THEN 1 "
        "WHEN 'growth' THEN 2 "
        "WHEN 'scale' THEN 3 "
        "WHEN 'enterprise' THEN 4 "
        "ELSE 50 END "
        "WHERE code IN ('starter', 'growth', 'scale', 'enterprise')"
    )


def downgrade():
    op.execute("UPDATE plans SET is_active = true WHERE code = 'pro'")
    op.drop_column('plans', 'sort_order')
    op.drop_column('plans', 'is_active')
