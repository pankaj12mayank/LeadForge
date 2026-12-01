from __future__ import annotations

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth.deps import (
    current_membership, current_org_id, require_admin, require_tenant_owner, require_user,
)
from app.db import get_db
from app.main import app
from app.models import (
    Membership, OrgRole, Organization, Payment, Plan, ProviderConfig, Role, User,
)
from app.services import payments as payment_service
from app.services.crypto import encrypt_secret
from app.services.provider_vault import ensure_provider_defaults, is_ai_provider


@pytest.fixture()
def client(db):
    tag = uuid.uuid4().hex[:10]
    owner = User(
        email=f"route-{tag}@x.test", password_hash="x", name="Route Tester", role=Role.system_owner
    )
    db.add(owner)
    db.flush()
    org = Organization(name=f"Route Org {tag}", owner_id=owner.id)
    db.add(org)
    db.flush()
    membership = Membership(user_id=owner.id, org_id=org.id, role=OrgRole.owner)
    db.add(membership)
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_admin] = lambda: owner
    app.dependency_overrides[require_user] = lambda: owner
    app.dependency_overrides[require_tenant_owner] = lambda: owner
    app.dependency_overrides[current_membership] = lambda: membership
    app.dependency_overrides[current_org_id] = lambda: org.id
    try:
        with TestClient(app) as test_client:
            yield test_client, db, org
    finally:
        app.dependency_overrides.clear()


def _configure_stripe(db):
    ensure_provider_defaults(db)
    row = db.query(ProviderConfig).filter(ProviderConfig.key == "stripe").first()
    row.enabled = True
    row.secret_ciphertext = encrypt_secret("sk_test_render")
    row.secondary_secret_ciphertext = encrypt_secret("pk_test_render")
    row.webhook_secret_ciphertext = encrypt_secret("whsec_test_render")
    row.is_default = False
    db.commit()
    return row


def test_gateway_credentials_save_without_masked_config_overwrite(client):
    http, db, org = client
    ensure_provider_defaults(db)
    row = db.query(ProviderConfig).filter(ProviderConfig.key == "razorpay").first()
    row.enabled = True
    row.config_json = {"provider": "razorpay", "mode": "test", "key_secret": "legacy-in-config"}
    db.commit()

    response = http.post(
        f"/admin/payment-providers/{row.id}/edit",
        data={
            "display_name": "Razorpay",
            "base_url": "https://api.razorpay.com/v1",
            "key_id": "kid_new",
            "key_secret": "ksec_new",
            "webhook_secret": "whsec_new",
            "config_json": json.dumps({
                "provider": "razorpay", "mode": "test", "key_secret": "kid••••••••"
            }),
            "enabled": "on",
            "is_default": "on",
        },
    )

    assert response.status_code == 200
    db.refresh(row)
    config = payment_service.billing_config(db, provider_key="razorpay")
    assert (config.key_id, config.key_secret, config.webhook_secret) == (
        "kid_new", "ksec_new", "whsec_new"
    )
    assert row.config_json["key_secret"] == "legacy-in-config"


def test_ai_engine_does_not_expose_second_provider_flow(client):
    http, db, org = client
    ensure_provider_defaults(db)
    before = [row.id for row in db.query(ProviderConfig).all() if is_ai_provider(row)]

    http.post(
        "/admin/ai-providers/new",
        data={"key": "second_ai", "display_name": "Second AI", "api_key": "x"},
    )
    http.post(f"/admin/ai-providers/{before[0]}/delete")

    after = [row.id for row in db.query(ProviderConfig).all() if is_ai_provider(row)]
    assert after == before


def test_admin_provider_and_payment_pages_render(client):
    http, db, org = client
    plan = db.query(Plan).order_by(Plan.id).first()
    if not plan:
        plan = Plan(code=f"pro_{uuid.uuid4().hex[:6]}", name="Pro", price_inr=2999, monthly_credits=300, seats=5, features={})
        db.add(plan)
        db.flush()
    payment = Payment(
        org_id=org.id, plan_id=plan.id, provider="razorpay", provider_order_id=f"order_{uuid.uuid4().hex}",
        status="captured", amount_inr=2999, credits=300, credits_granted=300,
        idempotency_key=f"order:{uuid.uuid4().hex}",
    )
    db.add(payment)
    db.commit()

    for path in (
        "/admin/ai-providers",
        "/admin/payment-providers",
        "/admin/payments",
        f"/admin/payments/{payment.id}",
    ):
        response = http.get(path)
        assert response.status_code == 200, f"{path}: {response.text[:300]}"
        if path == "/admin/payments":
            assert "Credit packages" not in response.text
            assert "Plan" in response.text


def test_admin_source_and_editor_pages_render(client):
    http, db, org = client

    sources = http.get("/admin/providers")
    assert sources.status_code == 200
    assert "Connection control" in sources.text
    assert "Public directories" in sources.text
    assert "No API key required" in sources.text

    ai = http.get("/admin/ai-providers")
    assert ai.status_code == 200
    assert "One provider is edited here" in ai.text
    assert "+ Add" not in ai.text

    gateways = http.get("/admin/payment-providers")
    assert gateways.status_code == 200
    assert "RAZORPAY SETUP" in gateways.text and "STRIPE SETUP" in gateways.text
    assert "/billing/webhook/stripe" in gateways.text

    payments = http.get("/admin/payments")
    assert payments.status_code == 200
    assert "10 per page" in payments.text

    editor = http.get("/admin/blog/new")
    assert editor.status_code == 200
    assert "CONTENT STUDIO" in editor.text
    assert 'name="publish_action"' in editor.text


def test_billing_portal_renders_without_wallet(client):
    http, db, org = client
    response = http.get("/billing/portal")
    assert response.status_code == 200
    assert "Active Plan" in response.text
    assert "Credit wallet" not in response.text


def test_checkout_page_renders(client, monkeypatch):
    http, db, org = client
    ensure_provider_defaults(db)
    razorpay = db.query(ProviderConfig).filter(ProviderConfig.key == "razorpay").first()
    razorpay.enabled = True
    razorpay.secret_ciphertext = encrypt_secret("rzp_test_render")
    razorpay.secondary_secret_ciphertext = encrypt_secret("rzp_secret_render")
    plan = db.query(Plan).filter(Plan.price_inr > 0).order_by(Plan.id).first()
    if not plan:
        plan = Plan(code=f"pro_{uuid.uuid4().hex[:6]}", name="Pro", price_inr=2999, monthly_credits=300, seats=5, features={})
        db.add(plan)
    db.commit()
    payment = Payment(
        org_id=org.id,
        plan_id=plan.id,
        provider="razorpay",
        provider_order_id=f"order_{uuid.uuid4().hex}",
        status="created",
        amount_inr=plan.price_inr,
        currency="INR",
        credits=plan.monthly_credits,
    )
    db.add(payment)
    db.commit()
    monkeypatch.setattr(
        payment_service,
        "create_order",
        lambda session, org_id, pl, **kwargs: payment,
    )
    response = http.post("/billing/checkout", data={"plan_id": plan.id})
    assert response.status_code == 200
    assert "Secure plan checkout" in response.text


def test_stripe_checkout_uses_hosted_url(client, monkeypatch):
    http, db, org = client
    _configure_stripe(db)
    plan = db.query(Plan).filter(Plan.price_inr > 0).order_by(Plan.id).first()
    if not plan:
        plan = Plan(code=f"pro_{uuid.uuid4().hex[:6]}", name="Pro", price_inr=2999, monthly_credits=300, seats=5, features={})
        db.add(plan)
        db.commit()
    payment = Payment(
        org_id=org.id,
        plan_id=plan.id,
        provider="stripe",
        provider_order_id=f"cs_{uuid.uuid4().hex}",
        checkout_url="https://checkout.stripe.com/c/pay/cs_test_render",
        status="created",
        amount_inr=plan.price_inr,
        currency="INR",
        credits=plan.monthly_credits,
    )
    db.add(payment)
    db.commit()
    monkeypatch.setattr(
        payment_service,
        "create_order",
        lambda session, org_id, pl, **kwargs: payment,
    )

    response = http.post(
        "/billing/checkout",
        data={"plan_id": plan.id, "gateway": "stripe"},
    )

    assert response.status_code == 200
    assert "Secure plan checkout" in response.text
    assert "https://checkout.stripe.com/c/pay/cs_test_render" in response.text
    assert "checkout.razorpay.com" not in response.text
