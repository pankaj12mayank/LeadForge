"""Razorpay and Stripe checkout, webhook ingestion and credit grants.

All credentials come from the provider vault via `resolve_billing_provider`.
`.env` is only the vault's final fallback; no route reads gateway settings
directly. Credits are never granted without a verified signature.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    CreditLedger, CreditPackage, Organization, Payment, Subscription, User, WebhookEvent,
)
from app.services import wallet
from app.services.notifications import send_notification
from app.services.provider_vault import resolve_billing_provider

log = logging.getLogger("leadforge.payments")

SUCCESS_STATUSES = frozenset({"captured", "charged"})
FAILED_STATUSES = frozenset({"failed", "refunded"})
DEFAULT_RAZORPAY_BASE_URL = "https://api.razorpay.com/v1"
DEFAULT_STRIPE_BASE_URL = "https://api.stripe.com/v1"

DEFAULT_CREDIT_PACKAGES = (
    ("starter_pack", "Starter Pack", "Top up for a small sourcing run.", 25, 499, 10),
    ("growth_pack", "Growth Pack", "Best value for recurring prospecting.", 100, 1499, 20),
    ("scale_pack", "Scale Pack", "For high-volume lead sourcing.", 300, 3999, 30),
)


def ensure_credit_packages(db: Session) -> None:
    """Seed sensible default credit packs without overwriting admin edits."""
    for code, name, description, credits, price, sort_order in DEFAULT_CREDIT_PACKAGES:
        if db.query(CreditPackage).filter(CreditPackage.code == code).first():
            continue
        db.add(CreditPackage(
            code=code,
            name=name,
            description=description,
            credits=credits,
            price_inr=price,
            currency="INR",
            is_active=True,
            sort_order=sort_order,
        ))
    db.flush()


class PaymentError(RuntimeError):
    """Base error for checkout failures that are safe to show to a user."""


class PaymentNotConfigured(PaymentError):
    pass


@dataclass(frozen=True)
class BillingConfig:
    """Normalized view of either gateway's vault credentials."""

    provider: str
    provider_name: str
    key_id: str | None
    key_secret: str | None
    webhook_secret: str | None
    base_url: str
    mode: str = "test"

    @property
    def configured(self) -> bool:
        return bool(self.key_id and self.key_secret)

    @property
    def public_key(self) -> str:
        return self.key_id or ""


def billing_config(db: Session | None, *, provider_key: str | None = None) -> BillingConfig:
    snap = resolve_billing_provider(db, provider_key=provider_key)
    key = (provider_key or snap.key or "razorpay").lower()
    if key == "stripe":
        # Stripe: publishable key is public, secret key stays server-side.
        return BillingConfig(
            provider="stripe",
            provider_name=snap.name or "Stripe",
            key_id=snap.api_secret if snap.enabled else None,
            key_secret=snap.api_key if snap.enabled else None,
            webhook_secret=snap.webhook_secret if snap.enabled else None,
            base_url=(snap.base_url or DEFAULT_STRIPE_BASE_URL).rstrip("/"),
            mode=settings.STRIPE_MODE,
        )
    return BillingConfig(
        provider="razorpay",
        provider_name=snap.name or "Razorpay",
        key_id=snap.api_key if snap.enabled else None,
        key_secret=snap.api_secret if snap.enabled else None,
        webhook_secret=snap.webhook_secret if snap.enabled else None,
        base_url=(snap.base_url or DEFAULT_RAZORPAY_BASE_URL).rstrip("/"),
        mode=settings.RAZORPAY_MODE,
    )


def configured_gateways(db: Session | None) -> list[BillingConfig]:
    """Enabled gateways that have enough credentials to take a payment."""
    return [
        config
        for config in (
            billing_config(db, provider_key="razorpay"),
            billing_config(db, provider_key="stripe"),
        )
        if config.configured
    ]


def require_billing_config(
    db: Session | None, *, provider_key: str | None = None
) -> BillingConfig:
    config = billing_config(db, provider_key=provider_key)
    if not config.configured:
        raise PaymentNotConfigured(
            "Online payments are not configured yet. Ask the system owner to set up a gateway "
            "in Admin → Gateway Setup."
        )
    return config


def verify_checkout_signature(
    order_id: str,
    payment_id: str,
    signature: str,
    db: Session | None,
    *,
    provider_key: str = "razorpay",
) -> bool:
    """Verify the Razorpay checkout signature with the vault-backed key secret."""
    secret = billing_config(db, provider_key=provider_key).key_secret
    if not secret or not signature:
        return False
    expected = hmac.new(
        secret.encode("utf-8"), f"{order_id}|{payment_id}".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_webhook_signature(
    body: bytes,
    signature: str | None,
    db: Session | None,
    *,
    provider_key: str = "razorpay",
) -> bool:
    """Verify a gateway webhook signature with the vault-backed secret."""
    if provider_key == "stripe":
        return verify_stripe_webhook_signature(body, signature, db)
    secret = billing_config(db, provider_key="razorpay").webhook_secret
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_stripe_webhook_signature(
    body: bytes, signature: str | None, db: Session | None
) -> bool:
    """Validate the Stripe-Signature header against the vault webhook secret."""
    config = billing_config(db, provider_key="stripe")
    secret = config.webhook_secret
    if not secret or not signature:
        return False
    parts: dict[str, str] = {}
    for item in signature.split(","):
        if "=" in item:
            name, value = item.split("=", 1)
            parts[name.strip()] = value.strip()
    timestamp = parts.get("t", "")
    signatures = parts.get("v1", "")
    if not timestamp or not signatures:
        return False
    try:
        if abs(int(time.time()) - int(timestamp)) > 300:
            return False
    except ValueError:
        return False
    signed = f"{timestamp}.".encode("utf-8") + body
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, value) for value in signatures.split(" "))


def create_order(
    db: Session,
    org_id: int,
    package: CreditPackage,
    *,
    receipt: str | None = None,
    provider_key: str | None = None,
) -> Payment:
    """Create a hosted checkout session and its local Payment record."""
    config = require_billing_config(db, provider_key=provider_key)
    if config.provider == "stripe":
        return _create_stripe_checkout(db, org_id, package, config, receipt=receipt)
    amount_paise = int(package.price_inr) * 100
    payload: dict[str, Any] = {
        "amount": amount_paise,
        "currency": package.currency or "INR",
        "receipt": receipt or f"lf_{org_id}_{package.code}_{uuid.uuid4().hex[:10]}",
        "notes": {
            "org_id": str(org_id),
            "package_code": package.code,
            "credits": str(package.credits),
        },
    }
    try:
        response = httpx.post(
            f"{config.base_url}/orders",
            auth=(config.key_id or "", config.key_secret or ""),
            json=payload,
            timeout=15,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("razorpay order creation failed: %s", exc)
        raise PaymentError(
            "The payment provider could not create an order. Please try again shortly; no credits were charged."
        ) from exc

    order_id = str(data.get("id") or "").strip()
    if not order_id:
        raise PaymentError("The payment provider returned an invalid order; no credits were charged.")

    payment = Payment(
        org_id=org_id,
        package_id=package.id,
        provider="razorpay",
        provider_order_id=order_id,
        status="created",
        amount_inr=int(package.price_inr),
        currency=package.currency or "INR",
        credits=int(package.credits),
        idempotency_key=f"order:{order_id}",
    )
    db.add(payment)
    db.commit()
    db.refresh(payment)
    return payment


def _stripe_auth(config: BillingConfig) -> tuple[str, str]:
    return (config.key_secret or "", "")


def _create_stripe_checkout(
    db: Session,
    org_id: int,
    package: CreditPackage,
    config: BillingConfig,
    *,
    receipt: str | None = None,
) -> Payment:
    """Create a Stripe Checkout Session and its local Payment record."""
    reference = receipt or f"lf_{org_id}_{package.code}_{uuid.uuid4().hex[:10]}"
    base = settings.BASE_URL.rstrip("/")
    payload = {
        "mode": "payment",
        "client_reference_id": str(org_id),
        "success_url": f"{base}/billing/checkout/stripe?session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{base}/billing/wallet",
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": (package.currency or "INR").lower(),
        "line_items[0][price_data][unit_amount]": str(int(package.price_inr) * 100),
        "line_items[0][price_data][product_data][name]": package.name,
        "line_items[0][price_data][product_data][description]": package.description or f"{package.credits} credits",
        "metadata[org_id]": str(org_id),
        "metadata[package_code]": package.code,
        "metadata[credits]": str(package.credits),
        "metadata[reference]": reference,
    }
    try:
        response = httpx.post(
            f"{config.base_url}/checkout/sessions",
            auth=_stripe_auth(config),
            data=payload,
            headers={
                "User-Agent": "LeadForge/1.0",
                "Idempotency-Key": f"lf_session_{uuid.uuid4().hex}",
            },
            timeout=15,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("stripe checkout creation failed: %s", exc)
        raise PaymentError(
            "Stripe could not start checkout. Please try again shortly; no credits were charged."
        ) from exc

    session_id = str(data.get("id") or "").strip()
    checkout_url = str(data.get("url") or "").strip()
    if not session_id or not checkout_url:
        raise PaymentError("Stripe returned an invalid checkout session; no credits were charged.")

    payment = Payment(
        org_id=org_id,
        package_id=package.id,
        provider="stripe",
        provider_order_id=session_id,
        checkout_url=checkout_url,
        status="created",
        amount_inr=int(package.price_inr),
        currency=package.currency or "INR",
        credits=int(package.credits),
        idempotency_key=f"session:{session_id}",
    )
    db.add(payment)
    db.commit()
    db.refresh(payment)
    return payment


def _find_stripe_payment(db: Session, session: dict[str, Any]) -> Payment | None:
    session_id = str(session.get("id") or "")
    payment = db.query(Payment).filter(Payment.provider_order_id == session_id).first()
    if payment:
        return payment
    metadata = session.get("metadata") or {}
    org_id = session.get("client_reference_id") or metadata.get("org_id")
    package_code = metadata.get("package_code")
    if not org_id or not package_code:
        return None
    package = db.query(CreditPackage).filter(CreditPackage.code == package_code).first()
    if not package:
        return None
    payment = Payment(
        org_id=int(org_id),
        package_id=package.id,
        provider="stripe",
        provider_order_id=session_id,
        status="created",
        amount_inr=int(session.get("amount_total") or package.price_inr * 100) // 100,
        currency=(session.get("currency") or package.currency or "INR").upper(),
        credits=int(metadata.get("credits") or package.credits),
        idempotency_key=f"session:{session_id}",
    )
    db.add(payment)
    db.flush()
    return payment


def complete_stripe_session(
    db: Session, session: dict[str, Any], *, event_id: str | None = None
) -> Payment | None:
    """Grant credits for a paid Stripe Checkout Session, exactly once."""
    if str(session.get("payment_status") or "") != "paid":
        return None
    payment = _find_stripe_payment(db, session)
    if not payment:
        return None
    payment_intent = session.get("payment_intent")
    if isinstance(payment_intent, dict):
        payment_intent = payment_intent.get("id")
    payment.provider_payment_id = str(payment_intent or payment.provider_payment_id or "")
    payment.webhook_event_id = event_id or payment.webhook_event_id
    payment.status = "captured"
    payment.error = None
    payment.updated_at = datetime.now(timezone.utc)
    db.commit()
    wallet.grant_payment_credits(
        db, payment, idempotency_key=f"payment:{payment.provider_payment_id or payment.id}"
    )
    _send_receipt(db, payment)
    return payment


def confirm_stripe_checkout(db: Session, session_id: str, *, org_id: int | None = None) -> Payment:
    """Verify a returned Checkout Session with Stripe before granting credits."""
    config = require_billing_config(db, provider_key="stripe")
    if not session_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", session_id):
        raise PaymentError("This checkout session is invalid. No credits were added.")
    try:
        response = httpx.get(
            f"{config.base_url}/checkout/sessions/{session_id}",
            auth=_stripe_auth(config),
            params={"expand[]": "payment_intent"},
            headers={"User-Agent": "LeadForge/1.0"},
            timeout=15,
        )
        response.raise_for_status()
        session = response.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("stripe session verification failed: %s", exc)
        raise PaymentError("Stripe could not verify this checkout. No credits were added.") from exc
    reference = session.get("client_reference_id") or (session.get("metadata") or {}).get("org_id")
    if org_id and str(reference or "") != str(org_id):
        raise PaymentError("This checkout belongs to another organization. No credits were added.")
    payment = complete_stripe_session(db, session)
    if not payment:
        raise PaymentError("This checkout was not paid. No credits were added.")
    return payment


def mark_stripe_payment_failed(db: Session, session: dict[str, Any]) -> bool:
    payment = _find_stripe_payment(db, session)
    if not payment or payment.status == "captured":
        return False
    payment.status = "failed"
    payment.error = str(session.get("error") or "Stripe checkout was not completed.")[:2000]
    db.commit()
    return True


def confirm_checkout(db: Session, payment: Payment, razorpay_payment_id: str) -> Payment:
    """Mark a locally created order paid after a verified checkout signature."""
    payment.provider_payment_id = razorpay_payment_id
    payment.status = "captured"
    payment.error = None
    payment.updated_at = datetime.now(timezone.utc)
    db.commit()
    wallet.grant_payment_credits(db, payment, idempotency_key=f"payment:{razorpay_payment_id}")
    _send_receipt(db, payment)
    return payment


def _entity(payload: dict[str, Any], *names: str) -> dict[str, Any]:
    # Razorpay webhooks wrap the event under `event`; checkout-style payloads
    # may carry `payload` at the top level. Never replace the root payload,
    # otherwise the entity container is lost.
    container = payload.get("payload") or {}
    if not container and isinstance(payload.get("event"), dict):
        container = payload["event"].get("payload") or {}
    for name in names:
        value = container.get(name)
        if isinstance(value, dict) and isinstance(value.get("entity"), dict):
            return value["entity"]
    return {}


def _find_payment(
    db: Session,
    *,
    order_id: str | None = None,
    payment_id: str | None = None,
) -> Payment | None:
    query = db.query(Payment)
    if payment_id:
        found = query.filter(Payment.provider_payment_id == payment_id).first()
        if found:
            return found
    if order_id:
        return query.filter(Payment.provider_order_id == order_id).order_by(Payment.created_at.desc()).first()
    return None


def _event_id(payload: dict[str, Any], header_event_id: str | None) -> str | None:
    if header_event_id:
        return header_event_id
    if isinstance(payload.get("event"), dict):
        event = payload["event"]
        return str(event.get("id") or payload.get("id") or "") or None
    for key in ("event_id", "id"):
        if payload.get(key):
            return str(payload[key])
    return None


def _event_name(payload: dict[str, Any]) -> str:
    event = payload.get("event")
    if isinstance(event, dict):
        return str(event.get("event") or event.get("type") or "")
    return str(event or payload.get("type") or "")


def _record_event(
    db: Session, event_id: str | None, payload: dict[str, Any], *, provider: str = "razorpay"
) -> bool:
    """Return False for a replayed webhook event."""
    if not event_id:
        return True
    if db.query(WebhookEvent).filter(WebhookEvent.event_id == event_id).first():
        return False
    db.add(WebhookEvent(
        provider=provider,
        event_id=event_id,
        payload=payload,
        processed_at=None,
    ))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return False
    return True


def _send_receipt(db: Session, payment: Payment) -> None:
    try:
        org = db.get(Organization, payment.org_id)
        owner = db.get(User, org.owner_id) if org else None
        package = db.get(CreditPackage, payment.package_id) if payment.package_id else None
        if not owner:
            return
        send_notification(
            "payment_receipt",
            owner.email,
            {
                "amount": f"₹{payment.amount_inr:,}",
                "plan_name": package.name if package else "Credit top-up",
                "credits": payment.credits,
            },
            db,
        )
    except Exception as exc:  # noqa: BLE001 - email must never fail a webhook
        log.warning("payment receipt notification failed: %s", exc)


def _handle_captured(db: Session, payload: dict[str, Any], event_id: str | None) -> str:
    entity = _entity(payload, "payment")
    payment_id = str(entity.get("id") or "")
    order_id = str(entity.get("order_id") or "")
    payment = _find_payment(db, order_id=order_id, payment_id=payment_id)
    if not payment:
        return "ignored"
    if payment.status == "refunded":
        return "ignored"
    payment.provider_payment_id = payment_id or payment.provider_payment_id
    payment.webhook_event_id = event_id
    payment.status = "captured"
    payment.error = None
    if entity.get("amount"):
        payment.amount_inr = int(entity["amount"]) // 100
    db.commit()
    wallet.grant_payment_credits(db, payment, idempotency_key=f"payment:{payment_id or payment.id}")
    _send_receipt(db, payment)
    return "captured"


def _handle_failed(db: Session, payload: dict[str, Any], event_id: str | None) -> str:
    entity = _entity(payload, "payment")
    payment = _find_payment(
        db,
        order_id=str(entity.get("order_id") or ""),
        payment_id=str(entity.get("id") or ""),
    )
    if not payment:
        return "ignored"
    payment.status = "failed"
    payment.webhook_event_id = event_id
    payment.error = str(
        entity.get("error_description")
        or (entity.get("error") or {}).get("description")
        or entity.get("error_code")
        or "Payment failed"
    )[:2000]
    db.commit()
    # Deliberately no credit grant on failure.
    return "failed"


def _handle_subscription_charged(db: Session, payload: dict[str, Any], event_id: str | None) -> str:
    entity = _entity(payload, "subscription")
    payment_entity = _entity(payload, "payment")
    subscription_id = str(entity.get("id") or "")
    if not subscription_id:
        return "ignored"
    sub = db.query(Subscription).filter(
        Subscription.razorpay_subscription_id == subscription_id
    ).first()
    if not sub:
        return "ignored"
    from app.models import Plan

    plan = db.get(Plan, sub.plan_id)
    sub.status = "active"
    db.commit()
    payment_id = str(payment_entity.get("id") or subscription_id)
    existing = _find_payment(db, payment_id=payment_id)
    if existing:
        payment = existing
    else:
        payment = Payment(
            org_id=sub.org_id,
            provider="razorpay",
            provider_payment_id=payment_id,
            status="captured",
            amount_inr=int(payment_entity.get("amount") or 0) // 100,
            currency="INR",
            credits=int(plan.monthly_credits) if plan else 0,
            idempotency_key=f"charge:{payment_id}",
            webhook_event_id=event_id,
        )
        db.add(payment)
    db.commit()
    db.refresh(payment)
    wallet.grant_payment_credits(db, payment, idempotency_key=f"payment:{payment_id}")
    _send_receipt(db, payment)
    return "charged"


def _handle_refund(db: Session, payload: dict[str, Any], event_id: str | None) -> str:
    entity = _entity(payload, "refund", "payment")
    payment_id = str(entity.get("payment_id") or entity.get("id") or "")
    payment = _find_payment(db, payment_id=payment_id)
    if not payment:
        return "ignored"
    payment.status = "refunded"
    payment.webhook_event_id = event_id
    db.commit()
    wallet.reverse_payment_credits(db, payment, idempotency_key=f"refund:{payment_id or payment.id}")
    return "refunded"


def ingest_webhook(
    db: Session,
    payload: dict[str, Any],
    *,
    event_id: str | None = None,
) -> dict[str, str]:
    """Process a verified Razorpay webhook with header-based dedupe.

    The caller must verify the signature before calling this function.
    """
    if not isinstance(payload, dict):
        return {"status": "ignored"}
    resolved_event_id = _event_id(payload, event_id)
    if not _record_event(db, resolved_event_id, payload):
        return {"status": "duplicate", "event_id": resolved_event_id or ""}

    name = _event_name(payload).lower()
    if name == "payment.captured":
        result = _handle_captured(db, payload, resolved_event_id)
    elif name == "payment.failed":
        result = _handle_failed(db, payload, resolved_event_id)
    elif name == "subscription.charged":
        result = _handle_subscription_charged(db, payload, resolved_event_id)
    elif name.startswith("refund") or name == "payment.refunded":
        result = _handle_refund(db, payload, resolved_event_id)
    else:
        result = "ignored"

    if resolved_event_id:
        record = db.query(WebhookEvent).filter(WebhookEvent.event_id == resolved_event_id).first()
        if record:
            record.processed_at = datetime.now(timezone.utc)
    db.commit()
    return {"status": result, "event_id": resolved_event_id or ""}


def ingest_stripe_webhook(
    db: Session,
    payload: dict[str, Any],
    *,
    event_id: str | None = None,
) -> dict[str, str]:
    """Process a verified Stripe webhook with header/event-id dedupe."""
    if not isinstance(payload, dict):
        return {"status": "ignored"}
    resolved_event_id = _event_id(payload, event_id)
    if not _record_event(db, resolved_event_id, payload, provider="stripe"):
        return {"status": "duplicate", "event_id": resolved_event_id or ""}

    name = _event_name(payload).lower()
    data = payload.get("data") or {}
    entity = data.get("object") if isinstance(data, dict) else None
    entity = entity if isinstance(entity, dict) else {}

    if name in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
        payment = complete_stripe_session(db, entity, event_id=resolved_event_id)
        result = "captured" if payment else "ignored"
    elif name in {"checkout.session.expired", "checkout.session.async_payment_failed"}:
        result = "failed" if mark_stripe_payment_failed(db, entity) else "ignored"
    elif name.startswith("charge.refund"):
        payment_intent = entity.get("payment_intent")
        if isinstance(payment_intent, dict):
            payment_intent = payment_intent.get("id")
        payment = _find_payment(db, payment_id=str(payment_intent or ""))
        if payment and payment.status != "refunded":
            payment.status = "refunded"
            payment.webhook_event_id = resolved_event_id
            db.commit()
            wallet.reverse_payment_credits(
                db, payment, idempotency_key=f"refund:{payment.provider_payment_id or payment.id}"
            )
            result = "refunded"
        else:
            result = "ignored"
    else:
        result = "ignored"

    if resolved_event_id:
        record = db.query(WebhookEvent).filter(WebhookEvent.event_id == resolved_event_id).first()
        if record:
            record.processed_at = datetime.now(timezone.utc)
    db.commit()
    return {"status": result, "event_id": resolved_event_id or ""}


def payment_metrics(db: Session) -> dict[str, Any]:
    """Real numbers for the admin payments dashboard."""
    all_payments = db.query(Payment).all()
    succeeded = [p for p in all_payments if p.status in SUCCESS_STATUSES]
    failed = [p for p in all_payments if p.status in FAILED_STATUSES]
    total_collected = sum(int(p.amount_inr or 0) for p in succeeded)
    by_status: dict[str, int] = {}
    for payment in all_payments:
        by_status[payment.status] = by_status.get(payment.status, 0) + 1

    now = datetime.now(timezone.utc)
    months: list[dict[str, Any]] = []
    for offset in range(5, -1, -1):
        month_index = now.year * 12 + (now.month - 1) - offset
        year, month = divmod(month_index, 12)
        month += 1
        start = now.replace(year=year, month=month, day=1, hour=0, minute=0, second=0, microsecond=0)
        end = start.replace(year=year + (month == 12), month=1 if month == 12 else month + 1)
        bucket = [p for p in all_payments if p.created_at and start <= p.created_at < end]
        months.append({
            "label": start.strftime("%b"),
            "count": len(bucket),
            "amount": sum(int(p.amount_inr or 0) for p in bucket if p.status in SUCCESS_STATUSES),
        })

    credits_granted = int(
        db.query(func.coalesce(func.sum(CreditLedger.delta), 0))
        .filter(CreditLedger.reason.like("payment %"))
        .scalar()
        or 0
    )
    attempted = len(succeeded) + len(failed)
    return {
        "total_collected": total_collected,
        "success_count": len(succeeded),
        "failed_count": len(failed),
        "success_rate": round((len(succeeded) / attempted * 100) if attempted else 0, 1),
        "credits_granted": credits_granted,
        "by_status": by_status,
        "by_month": months,
    }
