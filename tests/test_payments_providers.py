from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import uuid

from app.config import settings
from app.models import (
    CreditLedger, Organization, Payment, Plan, ProviderConfig, User, WebhookEvent,
)
from app.services import llm as llm_service
from app.services import payments as payment_service
from app.services import provider_tests
from app.services import provider_vault
from app.services import wallet as wallet_service
from app.services.crypto import encrypt_secret
from app.services.llm import LLMError, LLMResult
from app.services.provider_vault import (
    ProviderSnapshot, ensure_provider_defaults, provider_requires_key, provider_view,
    resolve_billing_provider, resolve_default_llm, resolve_provider,
)
from app.services.score import LeadScore


def _org(db) -> Organization:
    tag = uuid.uuid4().hex[:10]
    user = User(email=f"pay-{tag}@x.test", password_hash="x", name=f"Org {tag}")
    db.add(user)
    db.flush()
    org = Organization(name=f"Org {tag}", owner_id=user.id)
    db.add(org)
    db.commit()
    return org


def _configure_razorpay(db) -> ProviderConfig:
    ensure_provider_defaults(db)
    row = db.query(ProviderConfig).filter(ProviderConfig.key == "razorpay").first()
    row.enabled = True
    row.secret_ciphertext = encrypt_secret("kid_vault_123")
    row.secondary_secret_ciphertext = encrypt_secret("ksec_vault_456")
    row.webhook_secret_ciphertext = encrypt_secret("whsec_vault")
    row.is_default = True
    db.commit()
    return row


def _configure_stripe(db) -> ProviderConfig:
    ensure_provider_defaults(db)
    row = db.query(ProviderConfig).filter(ProviderConfig.key == "stripe").first()
    row.enabled = True
    row.secret_ciphertext = encrypt_secret("sk_test_vault")
    row.secondary_secret_ciphertext = encrypt_secret("pk_test_vault")
    row.webhook_secret_ciphertext = encrypt_secret("whsec_stripe_vault")
    row.is_default = False
    db.commit()
    return row


def _payment(db, org: Organization, suffix: str, status: str = "created", credits: int = 25) -> Payment:
    payment = Payment(
        org_id=org.id,
        provider="razorpay",
        provider_order_id=f"order_{suffix}",
        status=status,
        amount_inr=499,
        currency="INR",
        credits=credits,
        idempotency_key=f"order:order_{suffix}",
    )
    db.add(payment)
    db.commit()
    return payment


def _captured_payload(event_id: str, order_id: str, payment_id: str) -> dict:
    return {
        "event": {"id": event_id, "event": "payment.captured"},
        "payload": {"payment": {"entity": {
            "id": payment_id,
            "order_id": order_id,
            "amount": 49900,
            "currency": "INR",
            "status": "captured",
        }}},
    }


def test_webhook_dedupe_grants_credits_once(db):
    _configure_razorpay(db)
    org = _org(db)
    payment = _payment(db, org, uuid.uuid4().hex)
    event_id = f"evt_{uuid.uuid4().hex}"
    payload = _captured_payload(event_id, payment.provider_order_id, "pay_capture")

    first = payment_service.ingest_webhook(db, payload, event_id=event_id)
    second = payment_service.ingest_webhook(db, payload, event_id=event_id)

    assert first["status"] == "captured"
    assert second["status"] == "duplicate"
    assert wallet_service.get_credits(org.id, db) == 25
    assert db.query(WebhookEvent).filter(WebhookEvent.event_id == event_id).count() == 1
    assert db.query(CreditLedger).filter(CreditLedger.payment_id == payment.id).count() == 1


def test_credit_grant_is_idempotent(db):
    org = _org(db)
    payment = _payment(db, org, uuid.uuid4().hex, status="captured")
    key = f"payment:{payment.provider_payment_id or payment.id}"

    wallet_service.grant_payment_credits(db, payment, idempotency_key=f"idem_{key}")
    wallet_service.grant_payment_credits(db, payment, idempotency_key=f"idem_{key}")

    assert wallet_service.get_credits(org.id, db) == payment.credits
    assert db.query(CreditLedger).filter(CreditLedger.idempotency_key == f"idem_{key}").count() == 1


def test_failed_payment_grants_no_credits(db):
    _configure_razorpay(db)
    org = _org(db)
    payment = _payment(db, org, uuid.uuid4().hex)
    event_id = f"evt_fail_{uuid.uuid4().hex}"
    payload = {
        "event": {"id": event_id, "event": "payment.failed"},
        "payload": {"payment": {"entity": {
            "id": "pay_failed",
            "order_id": payment.provider_order_id,
            "error_description": "Insufficient funds",
        }}},
    }

    result = payment_service.ingest_webhook(db, payload, event_id=event_id)

    assert result["status"] == "failed"
    db.refresh(payment)
    assert payment.status == "failed"
    assert wallet_service.get_credits(org.id, db) == 0


def test_default_llm_resolution_prefers_marked_db_provider(db, monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    ensure_provider_defaults(db)
    db.commit()
    for existing in db.query(ProviderConfig).filter(ProviderConfig.is_default.is_(True)).all():
        existing.is_default = False
    row = ProviderConfig(
        key=f"custom_llm_{uuid.uuid4().hex[:8]}",
        display_name="Custom LLM",
        kind="llm",
        enabled=True,
        is_default=True,
        base_url="https://llm.example.test/v1",
        model="custom-model",
        secret_ciphertext=encrypt_secret("llm-key"),
        config_json={"provider": "openai"},
    )
    db.add(row)
    db.commit()

    resolved = resolve_default_llm(db)

    assert not isinstance(resolved, str)
    assert resolved.key == row.key
    assert resolved.api_key == "llm-key"
    assert resolved.model == "custom-model"


def test_provider_precedence_and_masked_secrets(db, monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "env-openai-key")
    ensure_provider_defaults(db)
    db.commit()
    row = db.query(ProviderConfig).filter(ProviderConfig.key == "openai").first()
    row.base_url = "https://db-openai.test/v1"
    row.model = "db-model"
    row.config_json = {"provider": "openai", "note": "db-wins"}
    row.secret_ciphertext = encrypt_secret("db-openai-key")
    db.commit()

    resolved = resolve_provider(db, "openai")
    assert resolved.api_key == "db-openai-key"
    assert resolved.base_url == "https://db-openai.test/v1"
    assert resolved.model == "db-model"
    assert resolved.config["note"] == "db-wins"

    row.enabled = False
    db.commit()
    disabled = resolve_provider(db, "openai")
    assert disabled.enabled is False
    assert disabled.api_key is None

    razorpay = _configure_razorpay(db)
    view = provider_view(razorpay)
    assert view["has_secret"] and view["has_api_secret"] and view["has_webhook_secret"]
    assert view["secret_mask"] != view["api_secret_mask"] != view["webhook_secret_mask"]
    for plaintext in ("kid_vault_123", "ksec_vault_456", "whsec_vault"):
        assert plaintext not in str(view)
    assert resolve_billing_provider(db).api_secret == "ksec_vault_456"


def test_payment_metrics_count_success_and_failure(db):
    org = _org(db)
    _payment(db, org, uuid.uuid4().hex, status="captured", credits=25)
    _payment(db, org, uuid.uuid4().hex, status="failed", credits=25)

    metrics = payment_service.payment_metrics(db)

    assert metrics["success_count"] >= 1
    assert metrics["failed_count"] >= 1
    assert metrics["total_collected"] >= 499
    assert 0 < metrics["success_rate"] < 100


def test_gateway_connection_tests_reject_bad_credentials(db, monkeypatch):
    razorpay = _configure_razorpay(db)
    stripe = _configure_stripe(db)

    class _Response:
        status_code = 401

    monkeypatch.setattr(provider_tests.requests, "get", lambda *args, **kwargs: _Response())

    for row in (razorpay, stripe):
        ok, message = provider_tests.test_provider(db, row)
        assert ok is False
        assert "rejected the credential" in message


def test_dual_gateway_configs_are_independent(db):
    _configure_razorpay(db)
    _configure_stripe(db)

    razorpay = payment_service.billing_config(db, provider_key="razorpay")
    stripe = payment_service.billing_config(db, provider_key="stripe")

    assert (razorpay.provider, razorpay.key_id, razorpay.key_secret) == (
        "razorpay", "kid_vault_123", "ksec_vault_456"
    )
    assert (stripe.provider, stripe.key_id, stripe.key_secret) == (
        "stripe", "pk_test_vault", "sk_test_vault"
    )
    assert {item.provider for item in payment_service.configured_gateways(db)} == {
        "razorpay", "stripe"
    }


def test_stripe_checkout_creates_hosted_payment(db, monkeypatch):
    org = _org(db)
    _configure_stripe(db)
    plan = db.query(Plan).filter(Plan.price_inr > 0).order_by(Plan.id).first()
    if not plan:
        plan = Plan(code=f"pro_{uuid.uuid4().hex[:6]}", name="Pro", price_inr=2999, monthly_credits=300, seats=5, features={})
        db.add(plan)
        db.commit()

    class _Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "id": "cs_test_create",
                "url": "https://checkout.stripe.com/c/pay/cs_test_create",
            }

    monkeypatch.setattr(payment_service.httpx, "post", lambda *args, **kwargs: _Response())

    payment = payment_service.create_order(db, org.id, plan, provider_key="stripe")

    assert payment.provider == "stripe"
    assert payment.plan_id == plan.id
    assert payment.provider_order_id == "cs_test_create"
    assert payment.checkout_url == "https://checkout.stripe.com/c/pay/cs_test_create"


def test_stripe_webhook_verifies_dedupes_and_grants_once(db):
    _configure_stripe(db)
    org = _org(db)
    session_id = f"cs_{uuid.uuid4().hex}"
    payment = Payment(
        org_id=org.id,
        provider="stripe",
        provider_order_id=session_id,
        status="created",
        amount_inr=499,
        currency="INR",
        credits=25,
        idempotency_key=f"session:{session_id}",
    )
    db.add(payment)
    db.commit()
    event_id = f"evt_stripe_{uuid.uuid4().hex}"
    payload = {
        "id": event_id,
        "type": "checkout.session.completed",
        "data": {"object": {
            "id": session_id,
            "payment_status": "paid",
            "client_reference_id": str(org.id),
            "metadata": {"org_id": str(org.id), "credits": "25"},
            "payment_intent": "pi_test_123",
            "amount_total": 49900,
            "currency": "inr",
        }},
    }
    body = json.dumps(payload).encode()
    timestamp = str(int(time.time()))
    digest = hmac.new(
        b"whsec_stripe_vault", f"{timestamp}.".encode() + body, hashlib.sha256
    ).hexdigest()

    assert payment_service.verify_webhook_signature(
        body, f"t={timestamp},v1={digest}", db, provider_key="stripe"
    )
    first = payment_service.ingest_stripe_webhook(db, payload, event_id=event_id)
    second = payment_service.ingest_stripe_webhook(db, payload, event_id=event_id)

    assert first["status"] == "captured"
    assert second["status"] == "duplicate"
    assert wallet_service.get_credits(org.id, db) == 25
    assert db.query(WebhookEvent).filter(WebhookEvent.event_id == event_id).one().provider == "stripe"


def test_ai_failover_skips_a_failed_rotated_provider(db, monkeypatch):
    primary = ProviderSnapshot(
        key="primary", name="Primary", kind="llm", base_url="https://primary.test/v1",
        config={"provider": "openai"},
    )
    fallback = ProviderSnapshot(
        key="fallback", name="Fallback", kind="llm", base_url="https://fallback.test/v1",
        config={"provider": "openai"},
    )
    monkeypatch.setattr(
        provider_vault, "ai_provider_candidates", lambda db=None, rotate=True: [primary, fallback]
    )
    attempted: list[str] = []

    async def _fake_call(system, user, schema, *, provider=None):
        attempted.append(getattr(provider, "key", str(provider)))
        if provider is primary:
            raise LLMError("primary is down")
        return LLMResult(LeadScore(score=70, tier="warm", reason="ok"), "{}", "fallback")

    monkeypatch.setattr(llm_service, "call_json", _fake_call)

    result = asyncio.run(llm_service.call_json_with_failover("system", "user", LeadScore, db=db))

    assert attempted == ["primary", "fallback"]
    assert result.provider == "fallback"
    assert result.obj is not None and result.obj.score == 70


def test_public_directories_need_no_api_key(db):
    ensure_provider_defaults(db)
    public = db.query(ProviderConfig).filter(ProviderConfig.key == "openstreetmap").first()
    api = db.query(ProviderConfig).filter(ProviderConfig.key == "apollo").first()

    view = provider_view(public)
    assert view["is_public"] is True
    assert view["requires_key"] is False
    assert view["has_secret"] is False
    assert provider_requires_key(api) is True
