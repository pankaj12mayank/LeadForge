"""role split: system owner, tenant owner and team member

Revision ID: e3f4a5b6c7d8
Revises: d2e3f4a5b6c7
Create Date: 2026-11-27 17:00:00.000000

"""
from alembic import op


revision = 'e3f4a5b6c7d8'
down_revision = 'd2e3f4a5b6c7'
branch_labels = None
depends_on = None


def upgrade():
    # ALTER TYPE ... ADD VALUE cannot run inside a transaction on PostgreSQL.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE role ADD VALUE IF NOT EXISTS 'system_owner'")
        op.execute("ALTER TYPE role ADD VALUE IF NOT EXISTS 'tenant_owner'")
        op.execute("ALTER TYPE role ADD VALUE IF NOT EXISTS 'team_member'")

    op.execute("""
        UPDATE users
        SET role = 'system_owner'
        WHERE role::text = 'admin'
    """)
    op.execute("""
        UPDATE users u
        SET role = 'tenant_owner'
        WHERE u.role::text = 'user'
          AND (
            EXISTS (SELECT 1 FROM organizations o WHERE o.owner_id = u.id)
            OR EXISTS (
              SELECT 1 FROM memberships m
              WHERE m.user_id = u.id AND m.role::text = 'owner'
            )
          )
    """)
    op.execute("""
        UPDATE users
        SET role = 'team_member'
        WHERE role::text = 'user'
    """)


def downgrade():
    # Keep the expanded type; only remap the data to legacy labels.
    op.execute("""
        UPDATE users
        SET role = 'admin'
        WHERE role::text = 'system_owner'
    """)
    op.execute("""
        UPDATE users
        SET role = 'user'
        WHERE role::text IN ('tenant_owner', 'team_member')
    """)
