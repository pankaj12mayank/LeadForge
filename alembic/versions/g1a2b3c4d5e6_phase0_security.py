"""Phase 0 security and job-lease columns.

Revision ID: g1a2b3c4d5e6
Revises: b7c8d9e0f1a2
Create Date: 2026-11-30 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'g1a2b3c4d5e6'
down_revision = 'b7c8d9e0f1a2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'users',
        sa.Column('session_version', sa.Integer(), nullable=False, server_default='0'),
    )
    op.add_column('jobs', sa.Column('lease_token', sa.String(64), nullable=True))
    op.add_column('jobs', sa.Column('heartbeat_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_jobs_lease_token', 'jobs', ['lease_token'])

    op.create_table(
        'password_reset_tokens',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column(
            'user_id',
            sa.Integer(),
            sa.ForeignKey('users.id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column('token_hash', sa.String(64), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_password_reset_tokens_user_id', 'password_reset_tokens', ['user_id'])
    op.create_index(
        'ix_password_reset_tokens_token_hash', 'password_reset_tokens', ['token_hash'], unique=True
    )

    op.create_table(
        'rate_limit_events',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('key', sa.String(255), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_rate_limit_events_key', 'rate_limit_events', ['key'])
    op.create_index('ix_rate_limit_events_created_at', 'rate_limit_events', ['created_at'])


def downgrade():
    op.drop_index('ix_rate_limit_events_created_at', table_name='rate_limit_events')
    op.drop_index('ix_rate_limit_events_key', table_name='rate_limit_events')
    op.drop_table('rate_limit_events')

    op.drop_index('ix_password_reset_tokens_token_hash', table_name='password_reset_tokens')
    op.drop_index('ix_password_reset_tokens_user_id', table_name='password_reset_tokens')
    op.drop_table('password_reset_tokens')

    op.drop_index('ix_jobs_lease_token', table_name='jobs')
    op.drop_column('jobs', 'heartbeat_at')
    op.drop_column('jobs', 'lease_token')
    op.drop_column('users', 'session_version')
