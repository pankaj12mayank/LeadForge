"""Published plan catalog: one canonical order, no legacy Pro in user surfaces."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth.deps import (
    current_membership, current_org_id, require_tenant_owner, require_user,
)
from app.db import get_db
from app.main import app
from app.models import Membership, OrgRole, Organization, Plan, Role, User
from app.services.plan_catalog import active_plans


PUBLISHED = (
    ("starter", "Starter", 1, 29),
    ("growth", "Growth", 2, 99),
    ("scale", "Scale", 3, 249),
    ("enterprise", "Enterprise", 4, 0),
)


def _put_plan(db, code, name, sort_order, price_usd, *, is_active=True):
    plan = db.query(Plan).filter(Plan.code == code).first()
    if plan is None:
        plan = Plan(code=code, name=name, price_inr=0, monthly_credits=50, seats=1, features={})
        db.add(plan)
    plan.name = name
    plan.sort_order = sort_order
    plan.is_active = is_active
    plan.price_usd_monthly = price_usd
    plan.features = {
        "scoring": "basic" if code == "starter" else "full",
        "saved_searches": code != "starter",
        "opener": code != "starter",
        "api_access": code != "starter",
    }
    return plan


def test_active_plans_uses_published_whitelist_and_display_order(db):
    for code, name, order, price in PUBLISHED:
        _put_plan(db, code, name, order, price)
    _put_plan(db, "pro", "Pro", 0, 99, is_active=False)
    _put_plan(db, "stale_pro", "Pro", 0, 99, is_active=True)
    db.flush()

    assert [p.code for p in active_plans(db)] == [
        "starter", "growth", "scale", "enterprise",
    ]
    db.rollback()


@pytest.fixture()
def catalog_client(db):
    tag = uuid.uuid4().hex[:10]
    owner = User(
        email=f"catalog-{tag}@x.test", password_hash="x", name="Catalog Owner",
        role=Role.tenant_owner,
    )
    db.add(owner)
    db.flush()
    org = Organization(name=f"Catalog Org {tag}", owner_id=owner.id)
    db.add(org)
    db.flush()
    membership = Membership(user_id=owner.id, org_id=org.id, role=OrgRole.owner)
    db.add(membership)
    for code, name, order, price in PUBLISHED:
        _put_plan(db, code, name, order, price)
    db.add(_put_plan(
        db, f"legacy_pro_{tag}", "Legacy Pro", 0, 99, is_active=True,
    ))
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_user] = lambda: owner
    app.dependency_overrides[require_tenant_owner] = lambda: owner
    app.dependency_overrides[current_membership] = lambda: membership
    app.dependency_overrides[current_org_id] = lambda: org.id
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def test_published_plans_render_in_order_without_legacy_pro(catalog_client):
    portal = catalog_client.get("/billing/portal")
    assert portal.status_code == 200
    assert "Legacy Pro" not in portal.text
    assert "Start Pro trial" not in portal.text
    assert all(name in portal.text for _, name, _, _ in PUBLISHED)
    assert portal.text.index("Starter") < portal.text.index("Growth")
    assert portal.text.index("Growth") < portal.text.index("Scale")
    assert portal.text.index("Scale") < portal.text.index("Enterprise")
    assert "Contact sales" in portal.text
    assert "Activate Enterprise" not in portal.text

    pricing = catalog_client.get("/pricing")
    assert pricing.status_code == 200
    assert "Legacy Pro" not in pricing.text
    assert "Start 14-day free trial" in pricing.text
    assert "Contact sales" in pricing.text
