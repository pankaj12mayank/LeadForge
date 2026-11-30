"""Phase 4 privacy: DSAR requests and compliance metadata.

Revision ID: k4l5m6n7o8p9
Revises: j3k4l5m6n7o8
Create Date: 2026-11-30 23:30:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'k4l5m6n7o8p9'
down_revision = 'j3k4l5m6n7o8'
branch_labels = None
depends_on = None

_request_kind = sa.Enum('access', 'export', 'delete', 'opt_out', name='privacyrequesttype')
_request_status = sa.Enum('open', 'completed', 'rejected', name='privacyrequeststatus')


def upgrade():
    op.add_column(
        'organizations',
        sa.Column('data_region', sa.String(32), nullable=False, server_default='us-east'),
    )
    op.add_column(
        'organizations',
        sa.Column('sale_opt_out', sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    op.create_table(
        'privacy_requests',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column(
            'org_id', sa.Integer(), sa.ForeignKey('organizations.id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column(
            'requested_by', sa.Integer(), sa.ForeignKey('users.id'), nullable=False
        ),
        sa.Column('kind', _request_kind, nullable=False),
        sa.Column('subject_email', sa.String(255), nullable=False, server_default=''),
        sa.Column('subject_domain', sa.String(255), nullable=True),
        sa.Column('status', _request_status, nullable=False, server_default='open'),
        sa.Column('due_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('note', sa.Text(), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_privacy_requests_org_id', 'privacy_requests', ['org_id'])
    op.create_index('ix_privacy_requests_requested_by', 'privacy_requests', ['requested_by'])
    op.create_index('ix_privacy_requests_status', 'privacy_requests', ['status'])


def downgrade():
    op.drop_index('ix_privacy_requests_status', table_name='privacy_requests')
    op.drop_index('ix_privacy_requests_requested_by', table_name='privacy_requests')
    op.drop_index('ix_privacy_requests_org_id', table_name='privacy_requests')
    op.drop_table('privacy_requests')
    _request_status.drop(op.get_bind(), checkfirst=True)
    _request_kind.drop(op.get_bind(), checkfirst=True)

    op.drop_column('organizations', 'sale_opt_out')
    op.drop_column('organizations', 'data_region')
