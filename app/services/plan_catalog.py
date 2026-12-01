from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import Plan

# The only plans that may be shown, subscribed to, or edited in the admin UI.
# Legacy "pro" stays in the database only for historical subscriptions/worker
# entitlements; it is never part of the published catalog.
CANONICAL_PLAN_CODES = ("starter", "growth", "scale", "enterprise")
RECOMMENDED_PLAN_CODE = "growth"
CONTACT_SALES_PLAN_CODE = "enterprise"


def active_plans(db: Session) -> list[Plan]:
    """Return the published plan catalog in a deliberate, stable order."""
    return (
        db.query(Plan)
        .filter(
            Plan.is_active.is_(True),
            Plan.code.in_(CANONICAL_PLAN_CODES),
        )
        .order_by(Plan.sort_order.asc(), Plan.id.asc())
        .all()
    )
