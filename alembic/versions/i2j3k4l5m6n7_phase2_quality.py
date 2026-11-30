"""Phase 2 pipeline quality: identity, provenance, verification, suppression, cost.

Revision ID: i2j3k4l5m6n7
Revises: h2i3j4k5l6m7
Create Date: 2026-11-30 20:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'i2j3k4l5m6n7'
down_revision = 'h2i3j4k5l6m7'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('jobs', sa.Column('started_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('jobs', sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('jobs', sa.Column('duration_ms', sa.Integer(), nullable=True))

    op.add_column('leads', sa.Column('identity_key', sa.String(128), nullable=True))
    op.create_index('ix_leads_identity_key', 'leads', ['identity_key'])
    op.create_unique_constraint('uq_lead_identity', 'leads', ['org_id', 'identity_key'])

    op.create_table(
        'lead_verifications',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('lead_id', sa.Integer(), sa.ForeignKey('leads.id', ondelete='CASCADE'), nullable=False),
        sa.Column('kind', sa.String(32), nullable=False),
        sa.Column('status', sa.String(32), nullable=False),
        sa.Column('provider', sa.String(64), nullable=False, server_default='local-syntax'),
        sa.Column('confidence', sa.Float(), nullable=False, server_default='0'),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('raw', sa.JSON(), nullable=True),
    )
    op.create_index('ix_lead_verifications_lead_id', 'lead_verifications', ['lead_id'])
    op.create_index('ix_lead_verifications_checked_at', 'lead_verifications', ['checked_at'])

    op.create_table(
        'lead_provenance',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('lead_id', sa.Integer(), sa.ForeignKey('leads.id', ondelete='CASCADE'), nullable=False),
        sa.Column('org_id', sa.Integer(), sa.ForeignKey('organizations.id', ondelete='CASCADE'), nullable=False),
        sa.Column('job_id', sa.Integer(), sa.ForeignKey('jobs.id', ondelete='SET NULL'), nullable=True),
        sa.Column('source_key', sa.String(128), nullable=True),
        sa.Column('source_type', sa.String(64), nullable=True),
        sa.Column('source_url', sa.String(1024), nullable=True),
        sa.Column('field_paths', sa.JSON(), nullable=True),
        sa.Column('query_hash', sa.String(64), nullable=True),
        sa.Column('captured_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('policy_snapshot', sa.JSON(), nullable=True),
        sa.Column('raw_reference', sa.JSON(), nullable=True),
    )
    op.create_index('ix_lead_provenance_lead_id', 'lead_provenance', ['lead_id'])
    op.create_index('ix_lead_provenance_org_id', 'lead_provenance', ['org_id'])
    op.create_index('ix_lead_provenance_job_id', 'lead_provenance', ['job_id'])
    op.create_index('ix_lead_provenance_query_hash', 'lead_provenance', ['query_hash'])

    op.create_table(
        'suppression_list',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('org_id', sa.Integer(), sa.ForeignKey('organizations.id', ondelete='CASCADE'), nullable=True),
        sa.Column('kind', sa.String(32), nullable=False),
        sa.Column('normalized_value', sa.String(512), nullable=False),
        sa.Column('reason', sa.String(255), nullable=True),
        sa.Column('source', sa.String(64), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('org_id', 'kind', 'normalized_value', name='uq_suppression_identity'),
    )
    op.create_index('ix_suppression_list_org_id', 'suppression_list', ['org_id'])
    op.create_index('ix_suppression_list_created_at', 'suppression_list', ['created_at'])

    op.create_table(
        'cost_events',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('org_id', sa.Integer(), sa.ForeignKey('organizations.id', ondelete='CASCADE'), nullable=True),
        sa.Column('job_id', sa.Integer(), sa.ForeignKey('jobs.id', ondelete='SET NULL'), nullable=True),
        sa.Column('provider', sa.String(64), nullable=False),
        sa.Column('operation', sa.String(64), nullable=False),
        sa.Column('units', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('cost_usd', sa.Float(), nullable=False, server_default='0'),
        sa.Column('success', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('latency_ms', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_cost_events_org_id', 'cost_events', ['org_id'])
    op.create_index('ix_cost_events_job_id', 'cost_events', ['job_id'])
    op.create_index('ix_cost_events_provider', 'cost_events', ['provider'])
    op.create_index('ix_cost_events_operation', 'cost_events', ['operation'])
    op.create_index('ix_cost_events_created_at', 'cost_events', ['created_at'])


def downgrade():
    op.drop_index('ix_cost_events_created_at', table_name='cost_events')
    op.drop_index('ix_cost_events_operation', table_name='cost_events')
    op.drop_index('ix_cost_events_provider', table_name='cost_events')
    op.drop_index('ix_cost_events_job_id', table_name='cost_events')
    op.drop_index('ix_cost_events_org_id', table_name='cost_events')
    op.drop_table('cost_events')

    op.drop_index('ix_suppression_list_created_at', table_name='suppression_list')
    op.drop_index('ix_suppression_list_org_id', table_name='suppression_list')
    op.drop_table('suppression_list')

    op.drop_index('ix_lead_provenance_query_hash', table_name='lead_provenance')
    op.drop_index('ix_lead_provenance_job_id', table_name='lead_provenance')
    op.drop_index('ix_lead_provenance_org_id', table_name='lead_provenance')
    op.drop_index('ix_lead_provenance_lead_id', table_name='lead_provenance')
    op.drop_table('lead_provenance')

    op.drop_index('ix_lead_verifications_checked_at', table_name='lead_verifications')
    op.drop_index('ix_lead_verifications_lead_id', table_name='lead_verifications')
    op.drop_table('lead_verifications')

    op.drop_constraint('uq_lead_identity', 'leads', type_='unique')
    op.drop_index('ix_leads_identity_key', table_name='leads')
    op.drop_column('leads', 'identity_key')

    op.drop_column('jobs', 'duration_ms')
    op.drop_column('jobs', 'finished_at')
    op.drop_column('jobs', 'started_at')
