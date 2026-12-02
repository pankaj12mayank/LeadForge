"""Phase 1 global billing: subscriptions, tax invoices, dunning and trial expiry."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.auth.deps import (
    current_membership, current_org_id, require_tenant_owner, require_user,
)
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import (
    BillingTransition,
    CreditLedger,
    CreditPackage,
    Invoice,
    Membership,
    OrgRole,
    Organization,
    Payment,
    Plan,
    ProviderConfig,
    Role,
    Search,
    Subscription,
    SubStatus,
    User,
    WebhookEvent,
)
from app.services import billing_state, payments as payment_service, wallet
from app.services.crypto import encrypt_secret
from app.services.provider_vault import ensure_provider_defaults


@pytest.fixture()
def client(db):
    tag = uuid.uuid4().hex[:10]
    owner = User(
        email=f"phase1-{tag}@x.test", password_hash="x", name="Phase One", role=Role.tenant_owner
    )
    db.add(owner)
    db.flush()
    org = Organization(name=f"Phase1 Org {tag}", owner_id=owner.id)
    db.add(org)
    db.flush()
    membership = Membership(user_id=owner.id, org_id=org.id, role=OrgRole.owner)
    db.add(membership)
    plan = Plan(
        code=f"growth_{tag}",
        name="Growth",
        price_usd_monthly=99,
        price_usd_annual=990,
        stripe_price_monthly_id="price_monthly_phase1",
        stripe_price_annual_id="price_annual_phase1",
        monthly_credits=300,
        seats=5,
        features={"scoring": "full"},
    )
    db.add(plan)
    db.flush()
    sub = Subscription(
        org_id=org.id,
        plan_id=plan.id,
        status=SubStatus.trialing,
        trial_ends_at=datetime.now(timezone.utc) + timedelta(days=settings.TRIAL_DAYS),
    )
    db.add(sub)
    db.flush()
    db.add(CreditLedger(org_id=org.id, delta=100, reason="test credits"))
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_user] = lambda: owner
    app.dependency_overrides[require_tenant_owner] = lambda: owner
    app.dependency_overrides[current_membership] = lambda: membership
    app.dependency_overrides[current_org_id] = lambda: org.id
    try:
        with TestClient(app) as test_client:
            yield test_client, db, org, plan, sub
    finally:
        app.dependency_overrides.clear()


def _configure_stripe(db):
    ensure_provider_defaults(db)
    row = db.query(ProviderConfig).filter(ProviderConfig.key == "stripe").first()
    row.enabled = True
    row.secret_ciphertext = encrypt_secret("sk_test_phase1")
    row.secondary_secret_ciphertext = encrypt_secret("pk_test_phase1")
    row.webhook_secret_ciphertext = encrypt_secret("whsec_phase1")
    row.is_default = True
    db.commit()
    return row


class _Response:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


def _invoice_payload(invoice_id, sub_id, *, kind="paid"):
    return {
        "id": f"evt_{invoice_id}_{kind}",
        "type": "invoice.paid" if kind == "paid" else f"invoice.{kind}",
        "data": {"object": {
            "id": invoice_id,
            "object": "invoice",
            "subscription": sub_id,
            "customer": "cus_phase1",
            "number": "LF-0001",
            "currency": "usd",
            "billing_reason": "subscription_cycle",
            "amount_paid": 9900 if kind == "paid" else 0,
            "amount_due": 9900,
            "tax": 900,
            "metadata": {"tax_transaction_id": "txn_phase1"},
            "hosted_invoice_url": f"https://invoice.stripe.com/i/{invoice_id}",
            "invoice_pdf": f"https://invoice.stripe.com/i/{invoice_id}/pdf",
            "lines": {"data": [{"subscription": sub_id}]},
        }},
    }


def test_trial_expiry_persists_and_blocks_new_and_rerun_searches(client):
    http, db, org, plan, sub = client
    sub.status = SubStatus.expired
    sub.trial_ends_at = datetime.now(timezone.utc) - timedelta(days=1)
    db.commit()

    created = http.post("/searches", data={"query": "fintech founders", "target_count": "5"}, follow_redirects=False)
    assert created.status_code == 303
    assert created.headers["location"].startswith("/billing/portal")

    search = Search(org_id=org.id, user_id=org.owner_id, query="fintech founders", plan_json={})
    db.add(search)
    db.commit()
    rerun = http.post(f"/searches/{search.id}/rerun", data={"target_count": "5"}, follow_redirects=False)
    assert rerun.status_code == 303
    assert rerun.headers["location"].startswith("/billing/portal")

    portal = http.get("/billing/portal")
    assert portal.status_code == 200
    assert "Access Paused" in portal.text
    assert "New searches are paused" in portal.text


def test_subscription_checkout_uses_stripe_subscription_mode(client, monkeypatch):
    http, db, org, plan, sub = client
    _configure_stripe(db)
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return _Response({"id": "cs_phase1", "url": "https://checkout.stripe.com/c/pay/cs_phase1"})

    monkeypatch.setattr(payment_service.httpx, "post", fake_post)
    response = http.post(
        "/billing/subscribe",
        data={"plan_code": plan.code, "gateway": "stripe", "interval": "year"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "https://checkout.stripe.com/c/pay/cs_phase1"
    assert captured["data"]["mode"] == "subscription"
    assert captured["data"]["automatic_tax[enabled]"] == "true"
    assert captured["data"]["client_reference_id"] == str(org.id)
    assert captured["data"]["line_items[0][price]"] == "price_annual_phase1"
    assert captured["data"]["subscription_data[metadata][org_id]"] == str(org.id)
    payment = db.query(Payment).filter(Payment.provider_order_id == "cs_phase1").one()
    assert payment.billing_reason == "subscription_create"
    assert payment.billing_interval == "year"
    assert payment.status == "created"


def test_invoice_paid_grants_credits_once_and_records_tax(client, monkeypatch):
    http, db, org, plan, sub = client
    _configure_stripe(db)
    sub.stripe_subscription_id = f"sub_phase1_{org.id}"
    sub.stripe_customer_id = f"cus_phase1_{org.id}"
    db.commit()
    payload = _invoice_payload("in_phase1_paid", f"sub_phase1_{org.id}")

    first = payment_service.ingest_stripe_webhook(db, payload, event_id=payload["id"])
    assert first["status"] == "invoice_paid"
    invoice = db.query(Invoice).filter(Invoice.provider_invoice_id == "in_phase1_paid").one()
    assert invoice.tax_minor == 900
    assert invoice.tax_transaction_id == "txn_phase1"
    assert invoice.pdf_url.endswith("/pdf")
    assert invoice.status == "paid"

    payment = db.query(Payment).filter(Payment.invoice_id == "in_phase1_paid").one()
    assert payment.currency == "USD"
    assert payment.status == "captured"
    assert payment.credits_granted == plan.monthly_credits
    assert wallet.get_credits(org.id, db) == 100 + plan.monthly_credits
    db.refresh(sub)
    assert sub.status == SubStatus.active
    assert db.query(BillingTransition).filter(BillingTransition.org_id == org.id).count() >= 1

    duplicate = payment_service.ingest_stripe_webhook(db, payload, event_id=payload["id"])
    assert duplicate["status"] == "duplicate"
    assert wallet.get_credits(org.id, db) == 100 + plan.monthly_credits


def test_invoice_failed_enters_grace_and_sends_dunning(client, monkeypatch):
    http, db, org, plan, sub = client
    _configure_stripe(db)
    sub.stripe_subscription_id = f"sub_phase1_{org.id}"
    sub.stripe_customer_id = f"cus_phase1_{org.id}"
    billing_state.transition(db, sub, SubStatus.active, reason="test activation")
    sent = []
    monkeypatch.setattr("app.services.email.send_email", lambda *a, **kw: sent.append(a) or True)

    payload = _invoice_payload("in_phase1_failed", f"sub_phase1_{org.id}", kind="payment_failed")
    result = payment_service.ingest_stripe_webhook(db, payload, event_id=payload["id"])
    assert result["status"] == "invoice_failed"
    db.refresh(sub)
    assert sub.status == SubStatus.past_due
    assert sub.grace_until is not None
    assert sub.dunning_stage >= 1
    assert billing_state.is_active(org.id, db) is True  # grace keeps access during grace window
    subjects = "\n".join(str(item[1]) for item in sent)
    assert "Action needed" in subjects


def test_payment_action_required_notifies_without_revoking_immediately(client, monkeypatch):
    http, db, org, plan, sub = client
    _configure_stripe(db)
    sub.stripe_subscription_id = f"sub_phase1_{org.id}"
    billing_state.transition(db, sub, SubStatus.active, reason="test activation")
    sent = []
    monkeypatch.setattr("app.services.email.send_email", lambda *a, **kw: sent.append(a) or True)

    payload = _invoice_payload("in_phase1_action", f"sub_phase1_{org.id}", kind="payment_action_required")
    result = payment_service.ingest_stripe_webhook(db, payload, event_id=payload["id"])
    assert result["status"] == "invoice_action_required"
    db.refresh(sub)
    assert sub.status == SubStatus.past_due
    payment = db.query(Payment).filter(Payment.invoice_id == "in_phase1_action").one()
    assert payment.status == "requires_action"
    assert any("confirm" in str(item[1]).lower() for item in sent)


def test_subscription_webhook_sync_is_idempotent(client):
    http, db, org, plan, sub = client
    _configure_stripe(db)
    sub.stripe_subscription_id = "sub_phase1_sync"
    billing_state.transition(db, sub, SubStatus.active, reason="test activation")
    entity = {
        "id": "sub_phase1_sync",
        "status": "past_due",
        "customer": "cus_phase1",
        "current_period_end": int((datetime.now(timezone.utc) + timedelta(days=30)).timestamp()),
        "metadata": {"org_id": str(org.id)},
        "items": {"data": [{"price": {"id": "price_monthly_phase1"}}]},
    }
    payload = {"id": "evt_sync_phase1", "type": "customer.subscription.updated", "data": {"object": entity}}
    first = payment_service.ingest_stripe_webhook(db, payload, event_id=payload["id"])
    assert first["status"] == "subscription_sync"
    db.refresh(sub)
    assert sub.status == SubStatus.past_due
    assert sub.current_period_end is not None
    second = payment_service.ingest_stripe_webhook(db, payload, event_id=payload["id"])
    assert second["status"] == "duplicate"


def test_trial_will_end_notifies_once(client, monkeypatch):
    http, db, org, plan, sub = client
    _configure_stripe(db)
    sub.stripe_subscription_id = "sub_phase1_trial"
    db.commit()
    sent = []
    monkeypatch.setattr("app.services.email.send_email", lambda *a, **kw: sent.append(a) or True)
    payload = {
        "id": "evt_trial_end_phase1",
        "type": "customer.subscription.trial_will_end",
        "data": {"object": {"id": "sub_phase1_trial", "status": "trialing"}},
    }
    result = payment_service.ingest_stripe_webhook(db, payload, event_id=payload["id"])
    assert result["status"] == "trial_will_end"
    db.refresh(sub)
    assert sub.trial_will_end_notified_at is not None
    assert any("trial" in str(item[1]).lower() for item in sent)
    again = payment_service.ingest_stripe_webhook(
        db, {**payload, "id": "evt_trial_end_phase1_2"}, event_id="evt_trial_end_phase1_2"
    )
    assert again["status"] == "ignored"


def test_refund_revokes_recurring_access_but_not_legacy_one_time(client):
    http, db, org, plan, sub = client
    sub.stripe_subscription_id = "sub_phase1_refund"
    billing_state.transition(db, sub, SubStatus.active, reason="test activation")
    payment = Payment(
        org_id=org.id,
        plan_id=plan.id,
        provider="stripe",
        provider_payment_id="pi_phase1_refund",
        provider_order_id="cs_phase1_refund",
        status="captured",
        amount_inr=99,
        currency="USD",
        credits=50,
        credits_granted=50,
        invoice_id="in_phase1_refund",
        stripe_subscription_id="sub_phase1_refund",
        billing_reason="subscription_cycle",
    )
    db.add(payment)
    db.add(CreditLedger(org_id=org.id, delta=50, reason="payment pi_phase1_refund", payment_id=payment.id))
    db.commit()
    payload = {
        "id": "evt_refund_phase1",
        "type": "charge.refunded",
        "data": {"object": {"payment_intent": "pi_phase1_refund"}},
    }
    assert payment_service.ingest_stripe_webhook(db, payload, event_id=payload["id"])["status"] == "refunded"
    db.refresh(sub)
    assert sub.status == SubStatus.past_due
    assert wallet.get_credits(org.id, db) == 100


def test_legacy_one_time_refund_does_not_change_plan(client):
    http, db, org, plan, sub = client
    billing_state.transition(db, sub, SubStatus.active, reason="test activation")
    payment = Payment(
        org_id=org.id,
        plan_id=plan.id,
        provider="razorpay",
        provider_payment_id="pay_legacy_refund",
        provider_order_id="order_legacy_refund",
        status="captured",
        amount_inr=999,
        currency="INR",
        credits=25,
        credits_granted=25,
    )
    db.add(payment)
    db.add(CreditLedger(org_id=org.id, delta=25, reason="payment pay_legacy_refund", payment_id=payment.id))
    db.commit()
    payload = {
        "id": f"evt_legacy_refund_{uuid.uuid4().hex}",
        "type": "charge.refunded",
        "data": {"object": {"payment_intent": "pay_legacy_refund"}},
    }
    assert payment_service.ingest_stripe_webhook(db, payload, event_id=payload["id"])["status"] == "refunded"
    db.refresh(sub)
    assert sub.status == SubStatus.active


def test_credit_pack_checkout_does_not_change_subscription(client, monkeypatch):
    http, db, org, plan, sub = client
    _configure_stripe(db)
    pack = CreditPackage(
        code="pack_phase1", name="50 credits", description="Top up", credits=50,
        price_usd=15, price_inr=1299, currency="USD", is_active=True,
    )
    db.add(pack)
    db.commit()
    monkeypatch.setattr(
        payment_service.httpx, "post",
        lambda *a, **kw: _Response({"id": "cs_pack_phase1", "url": "https://checkout.stripe.com/c/pay/cs_pack"}),
    )
    payment = payment_service.create_credit_pack_checkout(db, org.id, pack)
    assert payment.billing_reason == "credit_pack"
    assert payment.credits == 50
    assert payment.plan_id is None
    db.refresh(sub)
    assert sub.status == SubStatus.trialing
    assert db.query(Payment).filter(Payment.id == payment.id).one().billing_reason == "credit_pack"


def test_billing_portal_shows_only_active_credit_packs_with_currency(client):
    http, db, org, plan, sub = client
    db.add(CreditPackage(
        code="starter_pack", name="Starter Pack", description="Legacy", credits=25,
        price_usd=0, price_inr=499, currency="INR", is_active=True,
    ))
    db.add(CreditPackage(
        code="pack_50", name="50 credits", description="Global", credits=50,
        price_usd=15, price_inr=1299, currency="USD", is_active=True,
    ))
    db.add(CreditPackage(
        code="disabled_pack", name="Disabled", description="Hidden", credits=10,
        price_usd=5, price_inr=499, currency="USD", is_active=False,
    ))
    db.commit()

    portal = http.get("/billing/portal")

    # The super-admin credit pack editor (Admin → Plans) owns this catalog, so
    # every active pack is sold — not a hard-coded subset of codes.
    assert portal.status_code == 200
    assert "Starter Pack" in portal.text
    assert "499" in portal.text
    assert "$15" in portal.text
    assert "Disabled" not in portal.text
    assert "Credits stay available until used." in portal.text


def test_billing_portal_session_uses_stripe_customer(client, monkeypatch):
    http, db, org, plan, sub = client
    _configure_stripe(db)
    sub.stripe_customer_id = "cus_portal_phase1"
    db.commit()
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return _Response({"url": "https://billing.stripe.com/p/session/test"})

    monkeypatch.setattr(payment_service.httpx, "post", fake_post)
    response = http.post("/billing/portal/session", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "https://billing.stripe.com/p/session/test"
    assert captured["data"]["customer"] == "cus_portal_phase1"
    assert captured["data"]["return_url"].endswith("/billing/portal")


def test_state_machine_rejects_unknown_status_and_records_transitions(client):
    http, db, org, plan, sub = client
    assert billing_state.transition(db, sub, "not_a_status") is False
    assert billing_state.transition(db, sub, SubStatus.active, reason="manual activation") is True
    row = (
        db.query(BillingTransition)
        .filter(BillingTransition.org_id == org.id, BillingTransition.to_status == "active")
        .first()
    )
    assert row is not None
    assert row.from_status == "trialing"
    assert db.query(WebhookEvent).count() >= 0


def test_trial_configuration_is_canonical_even_with_legacy_env():
    from app.config import Settings

    legacy = Settings(
        APP_ENV="dev",
        SECRET_KEY="test-secret-key-do-not-use-in-prod-32chars",
        TRIAL_CREDITS=10,
        TRIAL_DAYS=7,
    )
    assert legacy.TRIAL_CREDITS == 25
    assert legacy.TRIAL_DAYS == 14
    assert settings.TRIAL_CREDITS == 25
    assert settings.TRIAL_DAYS == 14


def test_signup_creates_14_day_25_credit_trial(client):
    http, db, org, plan, sub = client
    email = f"trial-{uuid.uuid4().hex[:10]}@x.test"
    response = http.post(
        "/auth/signup",
        data={"email": email, "password": "TrialPass123!", "name": "Trial User", "plan": "growth"},
        headers={"X-Forwarded-For": f"10.9.{uuid.uuid4().int % 255}.{uuid.uuid4().int % 255}"},
        follow_redirects=False,
    )
    assert response.status_code == 303

    user = db.query(User).filter(User.email == email).one()
    new_org = db.query(Organization).filter(Organization.owner_id == user.id).one()
    new_sub = db.query(Subscription).filter(Subscription.org_id == new_org.id).one()
    assert new_sub.status == SubStatus.trialing

    ends = new_sub.trial_ends_at
    if ends.tzinfo is None:
        ends = ends.replace(tzinfo=timezone.utc)
    assert ends >= datetime.now(timezone.utc) + timedelta(days=13)

    ledger = (
        db.query(CreditLedger)
        .filter(CreditLedger.org_id == new_org.id, CreditLedger.reason == "trial signup")
        .one()
    )
    assert ledger.delta == 25


def test_grace_expiry_revokes_access_and_shows_read_only_portal(client):
    http, db, org, plan, sub = client
    sub.status = SubStatus.past_due
    sub.grace_until = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()

    assert billing_state.is_active(org.id, db) is False
    portal = http.get("/billing/portal")
    assert portal.status_code == 200
    assert "Access Paused" in portal.text
    assert "New searches are paused" in portal.text


def test_cancelled_subscription_is_inactive(client):
    http, db, org, plan, sub = client
    assert billing_state.is_active(org.id, db) is True  # trialing belongs to active entitlements
    assert billing_state.transition(db, sub, SubStatus.cancelled, reason="customer cancelled") is True
    assert billing_state.is_active(org.id, db) is False
    assert billing_state.entitlements(org.id, db)["read_only"] is True
