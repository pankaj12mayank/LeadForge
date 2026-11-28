"""wallet, payments, credit packages and multi-secret provider vault

Revision ID: f5a6b7c8d9e0
Revises: e3f4a5b6c7d8
Create Date: 2026-11-28 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'f5a6b7c8d9e0'
down_revision = 'e3f4a5b6c7d8'
branch_labels = None
depends_on = None


def upgrade():
    # Provider rows can now hold a key id + api secret + webhook secret, and one
    # provider per kind can be marked as the system default.
    op.add_column('provider_configs', sa.Column('secondary_secret_ciphertext', sa.Text(), nullable=True))
    op.add_column('provider_configs', sa.Column('webhook_secret_ciphertext', sa.Text(), nullable=True))
    op.add_column(
        'provider_configs',
        sa.Column('is_default', sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    op.create_table(
        'credit_packages',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('code', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('description', sa.Text(), nullable=False, server_default=''),
        sa.Column('credits', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('price_inr', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('currency', sa.String(length=8), nullable=False, server_default='INR'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_credit_packages_code'), 'credit_packages', ['code'], unique=True)
    op.create_index(op.f('ix_credit_packages_is_active'), 'credit_packages', ['is_active'], unique=False)

    op.create_table(
        'payments',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('package_id', sa.Integer(), nullable=True),
        sa.Column('provider', sa.String(length=32), nullable=False, server_default='razorpay'),
        sa.Column('provider_order_id', sa.String(length=255), nullable=True),
        sa.Column('provider_payment_id', sa.String(length=255), nullable=True),
        sa.Column('status', sa.String(length=32), nullable=False, server_default='created'),
        sa.Column('amount_inr', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('currency', sa.String(length=8), nullable=False, server_default='INR'),
        sa.Column('credits', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('credits_granted', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('idempotency_key', sa.String(length=128), nullable=True),
        sa.Column('webhook_event_id', sa.String(length=255), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['package_id'], ['credit_packages.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('idempotency_key'),
    )
    for column in ('org_id', 'provider_order_id', 'provider_payment_id', 'status', 'created_at'):
        op.create_index(op.f(f'ix_payments_{column}'), 'payments', [column], unique=False)
    op.create_index(op.f('ix_payments_idempotency_key'), 'payments', ['idempotency_key'], unique=True)
    op.create_index(op.f('ix_payments_webhook_event_id'), 'payments', ['webhook_event_id'], unique=False)

    op.add_column('credit_ledger', sa.Column('payment_id', sa.Integer(), nullable=True))
    op.add_column('credit_ledger', sa.Column('idempotency_key', sa.String(length=128), nullable=True))
    op.create_foreign_key(
        'fk_credit_ledger_payment_id', 'credit_ledger', 'payments', ['payment_id'], ['id'],
        ondelete='SET NULL',
    )
    op.create_index(op.f('ix_credit_ledger_payment_id'), 'credit_ledger', ['payment_id'], unique=False)
    op.create_index(op.f('ix_credit_ledger_idempotency_key'), 'credit_ledger', ['idempotency_key'], unique=True)
    op.create_index(op.f('ix_credit_ledger_created_at'), 'credit_ledger', ['created_at'], unique=False)
    op.create_unique_constraint('uq_credit_ledger_idempotency', 'credit_ledger', ['idempotency_key'])

    op.execute(
        """
        INSERT INTO credit_packages (code, name, description, credits, price_inr, currency, is_active, sort_order, created_at, updated_at)
        VALUES
          ('starter_pack', 'Starter Pack', 'Top up for a small sourcing run.', 25, 499, 'INR', TRUE, 10, now(), now()),
          ('growth_pack', 'Growth Pack', 'Best value for recurring prospecting.', 100, 1499, 'INR', TRUE, 20, now(), now()),
          ('scale_pack', 'Scale Pack', 'For high-volume lead sourcing.', 300, 3999, 'INR', TRUE, 30, now(), now())
        ON CONFLICT (code) DO NOTHING
        """
    )


def downgrade():
    op.execute("DELETE FROM credit_packages WHERE code IN ('starter_pack', 'growth_pack', 'scale_pack')")
    op.drop_constraint('uq_credit_ledger_idempotency', 'credit_ledger', type_='unique')
    op.drop_index(op.f('ix_credit_ledger_created_at'), table_name='credit_ledger')
    op.drop_index(op.f('ix_credit_ledger_idempotency_key'), table_name='credit_ledger')
    op.drop_index(op.f('ix_credit_ledger_payment_id'), table_name='credit_ledger')
    op.drop_constraint('fk_credit_ledger_payment_id', 'credit_ledger', type_='foreignkey')
    op.drop_column('credit_ledger', 'idempotency_key')
    op.drop_column('credit_ledger', 'payment_id')
    for column in ('webhook_event_id', 'idempotency_key', 'created_at', 'status', 'provider_payment_id', 'provider_order_id', 'org_id'):
        op.drop_index(op.f(f'ix_payments_{column}'), table_name='payments')
    op.drop_table('payments')
    op.drop_index(op.f('ix_credit_packages_is_active'), table_name='credit_packages')
    op.drop_index(op.f('ix_credit_packages_code'), table_name='credit_packages')
    op.drop_table('credit_packages')
    op.drop_column('provider_configs', 'is_default')
    op.drop_column('provider_configs', 'webhook_secret_ciphertext')
    op.drop_column('provider_configs', 'secondary_secret_ciphertext')
