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
    CreditLedger, CreditPackage, Invoice, Organization, Payment, Plan, Subscription, SubStatus, User,
    WebhookEvent,
)
from app.services import billing_state, wallet
from app.services.notifications import send_notification
from app.services.provider_vault import resolve_billing_provider

log = logging.getLogger("leadforge.payments")

SUCCESS_STATUSES = frozenset({"captured", "charged"})
FAILED_STATUSES = frozenset({"failed", "refunded"})
DEFAULT_RAZORPAY_BASE_URL = "https://api.razorpay.com/v1"
DEFAULT_STRIPE_BASE_URL = "https://api.stripe.com/v1"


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
    plan: Plan,
    *,
    receipt: str | None = None,
    provider_key: str | None = None,
) -> Payment:
    """Create a hosted checkout session for a subscription plan and its local Payment record."""
    config = require_billing_config(db, provider_key=provider_key)
    if config.provider == "stripe":
        return _create_stripe_checkout(db, org_id, plan, config, receipt=receipt)
    amount_paise = int(plan.price_inr) * 100
    payload: dict[str, Any] = {
        "amount": amount_paise,
        "currency": "INR",
        "receipt": receipt or f"lf_{org_id}_{plan.code}_{uuid.uuid4().hex[:10]}",
        "notes": {
            "org_id": str(org_id),
            "plan_code": plan.code,
            "credits": str(plan.monthly_credits),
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
        plan_id=plan.id,
        provider="razorpay",
        provider_order_id=order_id,
        status="created",
        amount_inr=int(plan.price_inr),
        currency="INR",
        credits=int(plan.monthly_credits),
        idempotency_key=f"order:{order_id}",
    )
    db.add(payment)
    db.commit()
    db.refresh(payment)
    return payment


def _stripe_auth(config: BillingConfig) -> tuple[str, str]:
    return (config.key_secret or "", "")


def _format_money(amount_major: int, currency: str) -> str:
    symbol = "$" if (currency or "").upper() == "USD" else "₹"
    return f"{symbol}{int(amount_major or 0):,}"


def _plan_price(plan: Plan, interval: str) -> tuple[int, str]:
    """Return (major units, currency) for the requested billing interval."""
    if interval == "year" and int(plan.price_usd_annual or 0) > 0:
        return int(plan.price_usd_annual), "USD"
    if interval == "month" and int(plan.price_usd_monthly or 0) > 0:
        return int(plan.price_usd_monthly), "USD"
    if int(plan.price_usd_monthly or 0) > 0:
        return int(plan.price_usd_monthly), "USD"
    return int(plan.price_inr or 0), "INR"


def _checkout_base() -> str:
    return settings.BASE_URL.rstrip("/")


def create_subscription_checkout(
    db: Session,
    org_id: int,
    plan: Plan,
    *,
    interval: str = "month",
    provider_key: str = "stripe",
) -> Payment:
    """Create a Stripe subscription Checkout Session with Stripe Tax enabled."""
    config = require_billing_config(db, provider_key=provider_key)
    if config.provider != "stripe":
        raise PaymentError("Subscription billing is available through Stripe only.")
    interval = "year" if interval == "year" else "month"
    price_id = plan.stripe_price_annual_id if interval == "year" else plan.stripe_price_monthly_id
    amount, currency = _plan_price(plan, interval)
    reference = f"lf_sub_{org_id}_{plan.code}_{interval}_{uuid.uuid4().hex[:10]}"
    payload: dict[str, Any] = {
        "mode": "subscription",
        "client_reference_id": str(org_id),
        "success_url": f"{_checkout_base()}/billing/checkout/stripe?session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{_checkout_base()}/billing/portal",
        "automatic_tax[enabled]": "true",
        "metadata[org_id]": str(org_id),
        "metadata[plan_code]": plan.code,
        "metadata[purpose]": "subscription",
        "metadata[billing_interval]": interval,
        "metadata[credits]": str(plan.monthly_credits),
        "metadata[reference]": reference,
        "subscription_data[metadata][org_id]": str(org_id),
        "subscription_data[metadata][plan_code]": plan.code,
        "subscription_data[metadata][billing_interval]": interval,
        "subscription_data[metadata][credits]": str(plan.monthly_credits),
    }
    if price_id:
        payload["line_items[0][price]"] = price_id
        payload["line_items[0][quantity]"] = "1"
    else:
        payload.update({
            "line_items[0][quantity]": "1",
            "line_items[0][price_data][currency]": currency.lower(),
            "line_items[0][price_data][unit_amount]": str(int(amount) * 100),
            "line_items[0][price_data][recurring][interval]": "year" if interval == "year" else "month",
        })
        if plan.stripe_product_id:
            payload["line_items[0][price_data][product]"] = plan.stripe_product_id
        else:
            payload["line_items[0][price_data][product_data][name]"] = f"{plan.name} Plan"
            payload["line_items[0][price_data][product_data][description]"] = (
                f"{plan.monthly_credits} credits per billing period · {plan.seats} seat(s)"
            )
    try:
        response = httpx.post(
            f"{config.base_url}/checkout/sessions",
            auth=_stripe_auth(config),
            data=payload,
            headers={
                "User-Agent": "LeadForge/1.0",
                "Idempotency-Key": f"lf_sub_session_{uuid.uuid4().hex}",
            },
            timeout=15,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("stripe subscription checkout failed: %s", exc)
        raise PaymentError("Stripe could not start subscription checkout. No charge was made.") from exc

    session_id = str(data.get("id") or "").strip()
    checkout_url = str(data.get("url") or "").strip()
    if not session_id or not checkout_url:
        raise PaymentError("Stripe returned an invalid checkout session; no charge was made.")
    payment = Payment(
        org_id=org_id,
        plan_id=plan.id,
        provider="stripe",
        provider_order_id=session_id,
        checkout_url=checkout_url,
        status="created",
        amount_inr=amount,
        currency=currency,
        credits=int(plan.monthly_credits or 0),
        idempotency_key=f"session:{session_id}",
        billing_reason="subscription_create",
        billing_interval=interval,
    )
    db.add(payment)
    db.commit()
    db.refresh(payment)
    return payment


def create_credit_pack_checkout(
    db: Session,
    org_id: int,
    package: CreditPackage,
    *,
    provider_key: str = "stripe",
) -> Payment:
    """Create a hosted checkout for a one-time credit pack; never changes plan state."""
    config = require_billing_config(db, provider_key=provider_key)
    reference = f"lf_pack_{org_id}_{package.code}_{uuid.uuid4().hex[:10]}"
    common = {
        "metadata[org_id]": str(org_id),
        "metadata[purpose]": "credit_pack",
        "metadata[package_code]": package.code,
        "metadata[package_id]": str(package.id),
        "metadata[credits]": str(package.credits),
        "metadata[reference]": reference,
    }
    if config.provider == "razorpay":
        amount = int(package.price_inr or 0)
        if amount <= 0:
            amount = int(package.price_usd or 0)
        payload = {
            "amount": amount * 100,
            "currency": "INR",
            "receipt": reference,
            "notes": {k.replace("metadata[", "").replace("]", ""): v for k, v in common.items()},
        }
        endpoint = f"{config.base_url}/orders"
    else:
        amount = int(package.price_usd or package.price_inr or 0)
        payload = {
            "mode": "payment",
            "client_reference_id": str(org_id),
            "success_url": f"{_checkout_base()}/billing/checkout/stripe?session_id={{CHECKOUT_SESSION_ID}}",
            "cancel_url": f"{_checkout_base()}/billing/portal",
            "automatic_tax[enabled]": "true",
            "line_items[0][quantity]": "1",
            **common,
        }
        if package.stripe_price_id:
            payload["line_items[0][price]"] = package.stripe_price_id
        else:
            payload["line_items[0][price_data][currency]"] = "usd"
            payload["line_items[0][price_data][unit_amount]"] = str(amount * 100)
            payload["line_items[0][price_data][product_data][name]"] = f"{package.name} Credit Pack"
        endpoint = f"{config.base_url}/checkout/sessions"
    try:
        response = httpx.post(
            endpoint,
            auth=(config.key_id or "", config.key_secret or "") if config.provider == "razorpay" else _stripe_auth(config),
            json=payload if config.provider == "razorpay" else None,
            data=payload if config.provider == "stripe" else None,
            headers={"User-Agent": "LeadForge/1.0", "Idempotency-Key": f"lf_pack_{uuid.uuid4().hex}"},
            timeout=15,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("credit pack checkout failed: %s", exc)
        raise PaymentError("The payment provider could not start credit-pack checkout. No charge was made.") from exc

    provider_id = str(data.get("id") or "").strip()
    if not provider_id:
        raise PaymentError("The payment provider returned an invalid checkout session.")
    payment = Payment(
        org_id=org_id,
        package_id=package.id,
        provider=config.provider,
        provider_order_id=provider_id,
        checkout_url=str(data.get("url") or "") or None,
        status="created",
        amount_inr=amount,
        currency="INR" if config.provider == "razorpay" else "USD",
        credits=int(package.credits or 0),
        idempotency_key=f"session:{provider_id}",
        billing_reason="credit_pack",
    )
    db.add(payment)
    db.commit()
    db.refresh(payment)
    return payment


def create_billing_portal_session(db: Session, org_id: int) -> str:
    """Return a Stripe Customer Portal URL for self-serve plan management."""
    config = require_billing_config(db, provider_key="stripe")
    sub = billing_state.current_subscription(db, org_id)
    if not sub or not sub.stripe_customer_id:
        raise PaymentError("Billing portal is not available until a Stripe subscription has been created.")
    try:
        response = httpx.post(
            f"{config.base_url}/billing_portal/sessions",
            auth=_stripe_auth(config),
            data={
                "customer": sub.stripe_customer_id,
                "return_url": f"{_checkout_base()}/billing/portal",
            },
            headers={"User-Agent": "LeadForge/1.0", "Idempotency-Key": f"lf_portal_{uuid.uuid4().hex}"},
            timeout=15,
        )
        response.raise_for_status()
        url = str(response.json().get("url") or "").strip()
    except Exception as exc:  # noqa: BLE001
        log.warning("stripe portal session failed: %s", exc)
        raise PaymentError("Stripe could not open the billing portal. Please try again.") from exc
    if not url:
        raise PaymentError("Stripe returned an invalid billing portal session.")
    return url


def _create_stripe_checkout(
    db: Session,
    org_id: int,
    plan: Plan,
    config: BillingConfig,
    *,
    receipt: str | None = None,
) -> Payment:
    """Create a Stripe Checkout Session for a subscription plan and its local Payment record."""
    reference = receipt or f"lf_{org_id}_{plan.code}_{uuid.uuid4().hex[:10]}"
    base = settings.BASE_URL.rstrip("/")
    payload = {
        "mode": "payment",
        "client_reference_id": str(org_id),
        "success_url": f"{base}/billing/checkout/stripe?session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{base}/billing/portal",
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": "inr",
        "line_items[0][price_data][unit_amount]": str(int(plan.price_inr) * 100),
        "line_items[0][price_data][product_data][name]": f"{plan.name} Plan",
        "line_items[0][price_data][product_data][description]": f"{plan.monthly_credits} monthly credits · {plan.seats} seat(s)",
        "metadata[org_id]": str(org_id),
        "metadata[plan_code]": plan.code,
        "metadata[credits]": str(plan.monthly_credits),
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
        plan_id=plan.id,
        provider="stripe",
        provider_order_id=session_id,
        checkout_url=checkout_url,
        status="created",
        amount_inr=int(plan.price_inr),
        currency="INR",
        credits=int(plan.monthly_credits),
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
    plan_code = metadata.get("plan_code")
    if not org_id or not plan_code:
        return None
    plan = db.query(Plan).filter(Plan.code == plan_code).first()
    if not plan:
        return None
    payment = Payment(
        org_id=int(org_id),
        plan_id=plan.id,
        provider="stripe",
        provider_order_id=session_id,
        status="created",
        amount_inr=int(session.get("amount_total") or plan.price_inr * 100) // 100,
        currency=(session.get("currency") or "INR").upper(),
        credits=int(metadata.get("credits") or plan.monthly_credits),
        idempotency_key=f"session:{session_id}",
    )
    db.add(payment)
    db.flush()
    return payment


def _activate_subscription_for_payment(db: Session, payment: Payment) -> None:
    """Activate or update the organization's Subscription to match the paid Plan."""
    if not payment.plan_id:
        return
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == payment.org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    period_end = datetime.now(timezone.utc) + timedelta(days=30)
    if not sub:
        sub = Subscription(
            org_id=payment.org_id,
            plan_id=payment.plan_id,
            status=SubStatus.trialing,
        )
        db.add(sub)
        db.flush()
    sub.plan_id = payment.plan_id
    sub.current_period_end = sub.current_period_end or period_end
    billing_state.transition(db, sub, SubStatus.active, reason="payment activated plan")


def complete_stripe_session(
    db: Session, session: dict[str, Any], *, event_id: str | None = None
) -> Payment | None:
    """Activate plan and grant credits for a paid Stripe Checkout Session, exactly once."""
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
    _activate_subscription_for_payment(db, payment)
    wallet.grant_payment_credits(
        db, payment, idempotency_key=f"payment:{payment.provider_payment_id or payment.id}"
    )
    _send_receipt(db, payment)
    return payment


def complete_subscription_checkout_session(
    db: Session, session: dict[str, Any], *, event_id: str | None = None
) -> Payment | None:
    """Link a subscription Checkout Session; credits arrive on the first paid invoice."""
    payment = _find_stripe_payment(db, session)
    if not payment:
        return None
    customer = session.get("customer")
    if isinstance(customer, dict):
        customer = customer.get("id")
    subscription = session.get("subscription")
    if isinstance(subscription, dict):
        subscription = subscription.get("id")
    if customer:
        billing_state.bind_customer(db, payment.org_id, str(customer))
    if subscription:
        payment.stripe_subscription_id = str(subscription)
        sub = billing_state.current_subscription(db, payment.org_id)
        if sub:
            sub.stripe_subscription_id = str(subscription)
    payment.webhook_event_id = event_id or payment.webhook_event_id
    payment.status = "captured" if str(session.get("payment_status") or "") == "paid" else "created"
    payment.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(payment)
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
    if str(session.get("mode") or "") == "subscription":
        payment = complete_subscription_checkout_session(db, session)
        if not payment:
            raise PaymentError("This subscription checkout could not be verified.")
        return payment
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
    _send_payment_failed(db, payment)
    return True


def confirm_checkout(db: Session, payment: Payment, razorpay_payment_id: str) -> Payment:
    """Mark a locally created order paid after a verified checkout signature."""
    payment.provider_payment_id = razorpay_payment_id
    payment.status = "captured"
    payment.error = None
    payment.updated_at = datetime.now(timezone.utc)
    db.commit()
    _activate_subscription_for_payment(db, payment)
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
        plan = db.get(Plan, payment.plan_id) if payment.plan_id else None
        if not owner:
            return
        send_notification(
            "payment_receipt",
            owner.email,
            {
                "amount": _format_money(payment.amount_inr, payment.currency),
                "plan_name": plan.name if plan else "Subscription plan",
                "credits": payment.credits,
                "gateway": (payment.provider or "gateway").title(),
                "payment_id": payment.id,
            },
            db,
        )
    except Exception as exc:  # noqa: BLE001 - email must never fail a webhook
        log.warning("payment receipt notification failed: %s", exc)


def _send_payment_failed(db: Session, payment: Payment) -> None:
    try:
        org = db.get(Organization, payment.org_id)
        owner = db.get(User, org.owner_id) if org else None
        plan = db.get(Plan, payment.plan_id) if payment.plan_id else None
        if not owner:
            return
        send_notification(
            "payment_failed",
            owner.email,
            {
                "amount": _format_money(payment.amount_inr, payment.currency),
                "plan_name": plan.name if plan else "Subscription plan",
                "gateway": (payment.provider or "gateway").title(),
                "reason": payment.error or "Payment could not be completed.",
            },
            db,
        )
    except Exception as exc:  # noqa: BLE001 - email must never fail a webhook
        log.warning("payment failed notification error: %s", exc)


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
    _activate_subscription_for_payment(db, payment)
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
    _send_payment_failed(db, payment)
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


def _tax_transaction_id(entity: dict[str, Any]) -> str | None:
    tax = entity.get("tax")
    if isinstance(tax, dict) and tax.get("transaction_id"):
        return str(tax["transaction_id"])
    metadata = entity.get("metadata") or {}
    return str(metadata.get("tax_transaction_id") or "") or None


def _invoice_payment(db: Session, entity: dict[str, Any], *, event_id: str | None) -> Payment | None:
    """Find or create the local payment represented by a Stripe invoice."""
    invoice_id = str(entity.get("id") or "")
    intent = entity.get("payment_intent")
    if isinstance(intent, dict):
        intent = intent.get("id")
    payment = db.query(Payment).filter(Payment.invoice_id == invoice_id).first()
    if not payment and intent:
        payment = db.query(Payment).filter(Payment.provider_payment_id == str(intent)).first()
    if payment:
        return payment
    sub = billing_state.find_subscription_by_invoice(db, entity)
    if not sub:
        return None
    plan = db.get(Plan, sub.plan_id) if sub.plan_id else None
    payment = Payment(
        org_id=sub.org_id,
        plan_id=sub.plan_id if plan else None,
        provider="stripe",
        provider_payment_id=str(intent or invoice_id),
        provider_order_id=str(intent or invoice_id),
        status="created",
        amount_inr=int(entity.get("amount_paid") or entity.get("amount_due") or 0) // 100,
        currency=str(entity.get("currency") or "usd").upper(),
        credits=int(plan.monthly_credits or 0) if plan else 0,
        idempotency_key=f"invoice:{invoice_id}",
        webhook_event_id=event_id,
        invoice_id=invoice_id,
        billing_reason=str(entity.get("billing_reason") or ""),
        stripe_subscription_id=sub.stripe_subscription_id,
    )
    db.add(payment)
    db.flush()
    return payment


def _record_invoice(
    db: Session, entity: dict[str, Any], payment: Payment, *, status: str
) -> Invoice:
    invoice_id = str(entity.get("id") or "")
    row = db.query(Invoice).filter(
        Invoice.provider == "stripe", Invoice.provider_invoice_id == invoice_id
    ).first()
    if not row:
        row = Invoice(
            org_id=payment.org_id,
            payment_id=payment.id,
            provider="stripe",
            provider_invoice_id=invoice_id,
        )
        db.add(row)
    row.payment_id = payment.id
    row.number = str(entity.get("number") or "") or None
    row.status = status
    row.currency = str(entity.get("currency") or "usd").upper()
    row.total_minor = int(entity.get("amount_paid") or entity.get("amount_due") or 0)
    row.tax_minor = int(entity.get("tax") or 0) if isinstance(entity.get("tax"), int) else 0
    row.subtotal_minor = max(0, row.total_minor - row.tax_minor)
    row.tax_transaction_id = _tax_transaction_id(entity)
    row.hosted_url = str(entity.get("hosted_invoice_url") or "") or None
    row.pdf_url = str(entity.get("invoice_pdf") or "") or None
    db.flush()
    return row


def _handle_invoice_paid(db: Session, entity: dict[str, Any], event_id: str | None) -> str:
    payment = _invoice_payment(db, entity, event_id=event_id)
    if not payment:
        return "ignored"
    invoice = _record_invoice(db, entity, payment, status="paid")
    total_minor = int(entity.get("amount_paid") or invoice.total_minor or 0)
    payment.status = "captured"
    payment.error = None
    payment.webhook_event_id = event_id
    payment.invoice_id = invoice.provider_invoice_id
    payment.invoice_url = invoice.hosted_url
    payment.invoice_pdf_url = invoice.pdf_url
    payment.tax_transaction_id = invoice.tax_transaction_id
    payment.tax_amount_minor = invoice.tax_minor
    payment.tax_currency = invoice.currency
    payment.billing_reason = str(entity.get("billing_reason") or "") or None
    payment.amount_inr = total_minor // 100
    payment.currency = invoice.currency
    if not payment.credits_granted:
        plan = db.get(Plan, payment.plan_id) if payment.plan_id else None
        if plan and not payment.credits:
            payment.credits = int(plan.monthly_credits or 0)
    db.commit()
    if not payment.credits_granted:
        wallet.grant_payment_credits(
            db, payment, idempotency_key=f"invoice:{invoice.provider_invoice_id}"
        )
    sub = billing_state.find_subscription_by_invoice(db, entity)
    if sub:
        billing_state.transition(
            db, sub, SubStatus.active, reason="invoice paid", event_id=event_id, notify=False
        )
    _send_receipt(db, payment)
    return "invoice_paid"


def _handle_invoice_failed(db: Session, entity: dict[str, Any], event_id: str | None) -> str:
    payment = _invoice_payment(db, entity, event_id=event_id)
    if not payment:
        return "ignored"
    invoice = _record_invoice(db, entity, payment, status="failed")
    payment.status = "failed"
    payment.error = "Invoice payment failed; subscription is in grace period."
    payment.webhook_event_id = event_id
    payment.invoice_id = invoice.provider_invoice_id
    db.commit()
    sub = billing_state.find_subscription_by_invoice(db, entity)
    if sub:
        billing_state.transition(
            db, sub, SubStatus.past_due, reason="invoice payment failed", event_id=event_id, notify=False
        )
        billing_state.add_dunning_stage(db, sub, event_id=event_id)
    _send_payment_failed(db, payment)
    return "invoice_failed"


def _handle_invoice_action_required(db: Session, entity: dict[str, Any], event_id: str | None) -> str:
    """A payment needs customer action (e.g. 3DS); keep access in grace and prompt them."""
    payment = _invoice_payment(db, entity, event_id=event_id)
    if not payment:
        return "ignored"
    invoice = _record_invoice(db, entity, payment, status="action_required")
    payment.status = "requires_action"
    payment.error = "Payment requires customer action."
    payment.webhook_event_id = event_id
    payment.invoice_id = invoice.provider_invoice_id
    db.commit()
    sub = billing_state.find_subscription_by_invoice(db, entity)
    if sub:
        if billing_state.transition(
            db, sub, SubStatus.past_due, reason="payment action required", event_id=event_id, notify=False
        ):
            billing_state.add_dunning_stage(db, sub, event_id=event_id)
        else:
            billing_state.add_dunning_stage(db, sub, event_id=f"action:{event_id or invoice.provider_invoice_id}")
    try:
        send_notification(
            "payment_action_required",
            _owner_email(db, payment.org_id),
            {
                "workspace_name": _workspace_name(db, payment.org_id),
                "billing_url": f"{settings.BASE_URL.rstrip('/')}/billing/portal",
                "invoice_url": invoice.hosted_url or "",
            },
            db,
        )
    except Exception:  # noqa: BLE001 - notification must never break billing
        pass
    return "invoice_action_required"


def _owner_email(db: Session, org_id: int) -> str:
    org = db.get(Organization, org_id)
    if not org:
        return ""
    owner = db.get(User, org.owner_id)
    return owner.email if owner else ""


def _workspace_name(db: Session, org_id: int) -> str:
    org = db.get(Organization, org_id)
    return org.name if org else "LeadForge workspace"


def _rollback_refunded_subscription(db: Session, payment: Payment) -> None:
    """Revoke recurring access only when a refunded invoice was the last payment."""
    if not payment.stripe_subscription_id and str(payment.billing_reason or "") not in {
        "subscription_create", "subscription_cycle", "subscription_update",
    }:
        return  # legacy one-time purchase: credits are reversed, plan is untouched
    later = None
    if payment.stripe_subscription_id:
        later = (
            db.query(Payment)
            .filter(
                Payment.org_id == payment.org_id,
                Payment.stripe_subscription_id == payment.stripe_subscription_id,
                Payment.status.in_(tuple(SUCCESS_STATUSES)),
                Payment.id != payment.id,
                Payment.created_at >= (payment.created_at or datetime.now(timezone.utc)),
            )
            .first()
        )
    if later:
        return
    sub = billing_state.current_subscription(db, payment.org_id)
    if sub and (
        not payment.stripe_subscription_id
        or sub.stripe_subscription_id == payment.stripe_subscription_id
    ):
        billing_state.transition(
            db, sub, SubStatus.past_due, reason="refunded subscription payment", notify=True
        )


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
        if str(entity.get("mode") or "") == "subscription":
            payment = complete_subscription_checkout_session(db, entity, event_id=resolved_event_id)
            result = "linked_subscription" if payment else "ignored"
        else:
            payment = complete_stripe_session(db, entity, event_id=resolved_event_id)
            result = "captured" if payment else "ignored"
    elif name in {"checkout.session.expired", "checkout.session.async_payment_failed"}:
        result = "failed" if mark_stripe_payment_failed(db, entity) else "ignored"
    elif name in {"customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"}:
        sub = billing_state.sync_stripe_subscription(db, entity, event_id=resolved_event_id)
        result = "subscription_sync" if sub else "ignored"
    elif name == "customer.subscription.trial_will_end":
        subscription_id = str(entity.get("id") or "")
        sub = db.query(Subscription).filter(
            Subscription.stripe_subscription_id == subscription_id
        ).first() if subscription_id else None
        result = "trial_will_end" if sub and billing_state.trial_will_end(db, sub) else "ignored"
    elif name in {"invoice.paid", "invoice.payment_succeeded"}:
        result = _handle_invoice_paid(db, entity, resolved_event_id)
    elif name == "invoice.payment_failed":
        result = _handle_invoice_failed(db, entity, resolved_event_id)
    elif name == "invoice.payment_action_required":
        result = _handle_invoice_action_required(db, entity, resolved_event_id)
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
            _rollback_refunded_subscription(db, payment)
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
