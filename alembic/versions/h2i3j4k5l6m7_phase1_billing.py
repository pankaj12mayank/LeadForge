"""Phase 1 global billing: subscriptions, invoices, state machine, trial abuse controls.

Revision ID: h2i3j4k5l6m7
Revises: g1a2b3c4d5e6
Create Date: 2026-11-30 18:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'h2i3j4k5l6m7'
down_revision = 'g1a2b3c4d5e6'
branch_labels = None
depends_on = None


def upgrade():
    # PostgreSQL enum values cannot be removed on downgrade; ADD IF NOT EXISTS
    # keeps repeated upgrade/downgrade/upgrade round-trips safe.
    op.execute("ALTER TYPE substatus ADD VALUE IF NOT EXISTS 'paused'")
    op.execute("ALTER TYPE substatus ADD VALUE IF NOT EXISTS 'expired'")

    op.add_column('plans', sa.Column('price_usd_monthly', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('plans', sa.Column('price_usd_annual', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('plans', sa.Column('stripe_product_id', sa.String(255), nullable=True))
    op.add_column('plans', sa.Column('stripe_price_monthly_id', sa.String(255), nullable=True))
    op.add_column('plans', sa.Column('stripe_price_annual_id', sa.String(255), nullable=True))
    op.add_column('plans', sa.Column('billing_interval', sa.String(16), nullable=False, server_default='month'))

    op.add_column('credit_packages', sa.Column('price_usd', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('credit_packages', sa.Column('stripe_price_id', sa.String(255), nullable=True))

    op.add_column('subscriptions', sa.Column('stripe_customer_id', sa.String(255), nullable=True))
    op.add_column('subscriptions', sa.Column('stripe_subscription_id', sa.String(255), nullable=True))
    op.add_column('subscriptions', sa.Column('cancel_at_period_end', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('subscriptions', sa.Column('grace_until', sa.DateTime(timezone=True), nullable=True))
    op.add_column('subscriptions', sa.Column('trial_will_end_notified_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('subscriptions', sa.Column('dunning_stage', sa.Integer(), nullable=False, server_default='0'))
    op.create_index('ix_subscriptions_stripe_customer_id', 'subscriptions', ['stripe_customer_id'])
    op.create_index('ix_subscriptions_stripe_subscription_id', 'subscriptions', ['stripe_subscription_id'])

    op.add_column('payments', sa.Column('invoice_id', sa.String(255), nullable=True))
    op.add_column('payments', sa.Column('invoice_url', sa.String(1024), nullable=True))
    op.add_column('payments', sa.Column('invoice_pdf_url', sa.String(1024), nullable=True))
    op.add_column('payments', sa.Column('tax_transaction_id', sa.String(255), nullable=True))
    op.add_column('payments', sa.Column('tax_amount_minor', sa.BigInteger(), nullable=False, server_default='0'))
    op.add_column('payments', sa.Column('tax_currency', sa.String(8), nullable=True))
    op.add_column('payments', sa.Column('billing_reason', sa.String(64), nullable=True))
    op.add_column('payments', sa.Column('billing_interval', sa.String(16), nullable=True))
    op.add_column('payments', sa.Column('stripe_subscription_id', sa.String(255), nullable=True))
    op.create_index('ix_payments_invoice_id', 'payments', ['invoice_id'])
    op.create_index('ix_payments_stripe_subscription_id', 'payments', ['stripe_subscription_id'])

    op.create_table(
        'invoices',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('org_id', sa.Integer(), sa.ForeignKey('organizations.id', ondelete='CASCADE'), nullable=False),
        sa.Column('payment_id', sa.Integer(), sa.ForeignKey('payments.id', ondelete='SET NULL'), nullable=True),
        sa.Column('provider', sa.String(32), nullable=False, server_default='stripe'),
        sa.Column('provider_invoice_id', sa.String(255), nullable=False),
        sa.Column('number', sa.String(255), nullable=True),
        sa.Column('status', sa.String(32), nullable=False, server_default='paid'),
        sa.Column('currency', sa.String(8), nullable=False, server_default='USD'),
        sa.Column('subtotal_minor', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('tax_minor', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('tax_transaction_id', sa.String(255), nullable=True),
        sa.Column('total_minor', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('hosted_url', sa.String(1024), nullable=True),
        sa.Column('pdf_url', sa.String(1024), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('provider', 'provider_invoice_id', name='uq_invoice_provider_id'),
    )
    op.create_index('ix_invoices_org_id', 'invoices', ['org_id'])
    op.create_index('ix_invoices_payment_id', 'invoices', ['payment_id'])
    op.create_index('ix_invoices_status', 'invoices', ['status'])
    op.create_index('ix_invoices_created_at', 'invoices', ['created_at'])

    op.create_table(
        'billing_transitions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('org_id', sa.Integer(), sa.ForeignKey('organizations.id', ondelete='CASCADE'), nullable=False),
        sa.Column('from_status', sa.String(32), nullable=True),
        sa.Column('to_status', sa.String(32), nullable=False),
        sa.Column('reason', sa.String(255), nullable=False, server_default=''),
        sa.Column('idempotency_key', sa.String(255), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_billing_transitions_org_id', 'billing_transitions', ['org_id'])
    op.create_index('ix_billing_transitions_created_at', 'billing_transitions', ['created_at'])
    op.create_index(
        'ix_billing_transitions_idempotency_key', 'billing_transitions', ['idempotency_key'], unique=True
    )

    op.create_table(
        'trial_enrollments',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('org_id', sa.Integer(), sa.ForeignKey('organizations.id', ondelete='CASCADE'), nullable=False),
        sa.Column('email_domain', sa.String(255), nullable=False),
        sa.Column('fingerprint_hash', sa.String(64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_trial_enrollments_org_id', 'trial_enrollments', ['org_id'])
    op.create_index('ix_trial_enrollments_email_domain', 'trial_enrollments', ['email_domain'], unique=True)
    op.create_index('ix_trial_enrollments_fingerprint_hash', 'trial_enrollments', ['fingerprint_hash'], unique=True)
    op.create_index('ix_trial_enrollments_created_at', 'trial_enrollments', ['created_at'])


def downgrade():
    op.drop_index('ix_trial_enrollments_created_at', table_name='trial_enrollments')
    op.drop_index('ix_trial_enrollments_fingerprint_hash', table_name='trial_enrollments')
    op.drop_index('ix_trial_enrollments_email_domain', table_name='trial_enrollments')
    op.drop_index('ix_trial_enrollments_org_id', table_name='trial_enrollments')
    op.drop_table('trial_enrollments')

    op.drop_index('ix_billing_transitions_created_at', table_name='billing_transitions')
    op.drop_index('ix_billing_transitions_idempotency_key', table_name='billing_transitions')
    op.drop_index('ix_billing_transitions_org_id', table_name='billing_transitions')
    op.drop_table('billing_transitions')

    op.drop_index('ix_invoices_created_at', table_name='invoices')
    op.drop_index('ix_invoices_status', table_name='invoices')
    op.drop_index('ix_invoices_payment_id', table_name='invoices')
    op.drop_index('ix_invoices_org_id', table_name='invoices')
    op.drop_table('invoices')

    op.drop_index('ix_payments_stripe_subscription_id', table_name='payments')
    op.drop_index('ix_payments_invoice_id', table_name='payments')
    for column in (
        'stripe_subscription_id', 'billing_interval', 'billing_reason', 'tax_currency',
        'tax_amount_minor', 'tax_transaction_id', 'invoice_pdf_url', 'invoice_url', 'invoice_id',
    ):
        op.drop_column('payments', column)

    op.drop_index('ix_subscriptions_stripe_subscription_id', table_name='subscriptions')
    op.drop_index('ix_subscriptions_stripe_customer_id', table_name='subscriptions')
    for column in (
        'dunning_stage', 'trial_will_end_notified_at', 'grace_until',
        'cancel_at_period_end', 'stripe_subscription_id', 'stripe_customer_id',
    ):
        op.drop_column('subscriptions', column)

    op.drop_column('credit_packages', 'stripe_price_id')
    op.drop_column('credit_packages', 'price_usd')

    for column in (
        'billing_interval', 'stripe_price_annual_id', 'stripe_price_monthly_id',
        'stripe_product_id', 'price_usd_annual', 'price_usd_monthly',
    ):
        op.drop_column('plans', column)
