"""Normalize active credit pack catalog to global USD packs.

Revision ID: l5m6n7o8p9q0
Revises: k4l5m6n7o8p9
Create Date: 2026-12-01
"""
from alembic import op
import sqlalchemy as sa

revision = 'l5m6n7o8p9q0'
down_revision = 'k4l5m6n7o8p9'
branch_labels = None
depends_on = None

LEGACY_CODES = ('starter_pack', 'growth_pack', 'scale_pack')
GLOBAL_PACKS = (
    {'code': 'pack_50', 'name': '50 credits', 'description': 'Small top-up for a focused search sprint.', 'credits': 50, 'price_usd': 15, 'price_inr': 1299, 'currency': 'USD', 'sort_order': 1},
    {'code': 'pack_200', 'name': '200 credits', 'description': 'Most popular top-up for active pipelines.', 'credits': 200, 'price_usd': 49, 'price_inr': 3999, 'currency': 'USD', 'sort_order': 2},
    {'code': 'pack_750', 'name': '750 credits', 'description': 'Bulk top-up for agencies and large teams.', 'credits': 750, 'price_usd': 149, 'price_inr': 11999, 'currency': 'USD', 'sort_order': 3},
)


def upgrade():
    # Legacy INR packs were seeded by f5a6b7c8d9e0 and were never assigned USD
    # prices. Keep historical payment references intact, but stop showing them.
    op.execute(
        sa.text(
            "UPDATE credit_packages SET is_active = false, updated_at = now() "
            "WHERE code IN ('starter_pack', 'growth_pack', 'scale_pack')"
        )
    )
    for pack in GLOBAL_PACKS:
        op.execute(
            f"""
            INSERT INTO credit_packages
                (code, name, description, credits, price_inr, price_usd, currency,
                 is_active, sort_order, created_at, updated_at)
            VALUES
                ('{pack['code']}', '{pack['name']}', '{pack['description']}',
                 {pack['credits']}, {pack['price_inr']}, {pack['price_usd']},
                 '{pack['currency']}', true, {pack['sort_order']}, now(), now())
            ON CONFLICT (code) DO UPDATE SET
                name = EXCLUDED.name,
                description = EXCLUDED.description,
                credits = EXCLUDED.credits,
                price_inr = EXCLUDED.price_inr,
                price_usd = EXCLUDED.price_usd,
                currency = EXCLUDED.currency,
                is_active = true,
                sort_order = EXCLUDED.sort_order,
                updated_at = now()
            """
        )


def downgrade():
    for pack in GLOBAL_PACKS:
        op.execute(
            "UPDATE credit_packages SET is_active = false, updated_at = now() "
            f"WHERE code = '{pack['code']}'"
        )
    op.execute(
        "UPDATE credit_packages SET is_active = true, updated_at = now() "
        "WHERE code IN ('starter_pack', 'growth_pack', 'scale_pack')"
    )
