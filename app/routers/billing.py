from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Form, Header, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from sqlalchemy.orm import Session

from app.auth.deps import (
    can_manage_billing, current_membership, current_org_id, require_tenant_owner, require_user,
)
from app.config import settings
from app.db import SessionLocal, get_db
from app.models import (
    CreditPackage, Payment, Plan, Subscription, SubStatus, WebhookEvent,
)
from app.responses import redirect_with_toast
from app.services import payments as payments_service
from app.services import wallet as wallet_service

log = logging.getLogger("leadforge.billing")

router = APIRouter()


def _render(request: Request, template: str, status_code: int = 200, user=None, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    ctx.setdefault("user", user)
    return HTMLResponse(
        templates.get_template(template).render(**ctx), status_code=status_code
    )


@router.get("/billing/pricing")
def pricing_page(request: Request, user=Depends(require_user)):
    return _render(request, "pricing.html", settings=settings, user=user)


@router.post("/billing/subscribe")
def subscribe(
    request: Request,
    plan_code: str = Form("pro"),
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    """Retained plan switch for existing plan cards; paid top-ups use checkout."""
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    plan = db.query(Plan).filter(Plan.code == plan_code).first()
    if sub:
        if plan:
            sub.plan_id = plan.id
        sub.status = SubStatus.active
    elif plan:
        db.add(Subscription(
            org_id=org_id,
            plan_id=plan.id,
            status=SubStatus.active,
            razorpay_subscription_id=f"sub_stub_{org_id}",
        ))
    db.commit()
    plan_name = plan.name if plan else plan_code
    return redirect_with_toast("/billing/portal", f"Switched to {plan_name}.", "ok", "Plan updated")


@router.get("/billing/portal")
def billing_portal(
    request: Request,
    user=Depends(require_user),
    membership=Depends(current_membership),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    plan = db.get(Plan, sub.plan_id) if sub else None
    plans = db.query(Plan).order_by(Plan.price_inr).all()
    credits = wallet_service.get_credits(org_id, db)
    billing = payments_service.billing_config(db)
    return _render(
        request,
        "portal.html",
        active_page="billing",
        page_title="Billing & Plans",
        page_sub="Manage your organization subscription and credit allowance",
        sub=sub,
        plan=plan,
        plans=plans,
        credits=credits,
        settings=settings,
        billing=billing,
        razorpay_key=billing.public_key,
        mode=billing.mode,
        can_manage_billing=can_manage_billing(user, membership),
        membership=membership,
        user=user,
    )


@router.get("/billing/wallet")
def wallet_page(
    request: Request,
    user=Depends(require_user),
    membership=Depends(current_membership),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    payments_service.ensure_credit_packages(db)
    db.commit()
    statement = wallet_service.statement(org_id, db)
    packages = db.query(CreditPackage).filter(
        CreditPackage.is_active.is_(True)
    ).order_by(CreditPackage.sort_order, CreditPackage.id).all()
    billing = payments_service.billing_config(db)
    gateways = payments_service.configured_gateways(db)
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    plan = db.get(Plan, sub.plan_id) if sub else None
    return _render(
        request,
        "wallet.html",
        active_page="wallet",
        page_title="Credit Wallet",
        page_sub="Your credit balance, top-up history and available credit packs",
        statement=statement,
        packages=packages,
        billing=billing,
        gateways=gateways,
        can_manage_billing=can_manage_billing(user, membership),
        credits=statement["balance"],
        sub=sub,
        plan=plan,
        membership=membership,
        settings=settings,
        user=user,
    )


@router.post("/billing/checkout")
def credit_checkout(
    request: Request,
    package_id: int = Form(...),
    gateway: str = Form(""),
    user=Depends(require_tenant_owner),
    membership=Depends(current_membership),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    payments_service.ensure_credit_packages(db)
    db.commit()
    package = db.get(CreditPackage, package_id)
    if not package or not package.is_active:
        return redirect_with_toast(
            "/billing/wallet", "That credit pack is not available.", "warn", "Checkout unavailable"
        )
    provider_key = (gateway or "").strip().lower() or None
    try:
        payment = payments_service.create_order(db, org_id, package, provider_key=provider_key)
    except payments_service.PaymentNotConfigured as exc:
        return redirect_with_toast("/billing/wallet", str(exc), "warn", "Payments not configured")
    except payments_service.PaymentError as exc:
        return redirect_with_toast("/billing/wallet", str(exc), "bad", "Checkout failed")

    billing = payments_service.billing_config(db, provider_key=payment.provider)
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    plan = db.get(Plan, sub.plan_id) if sub else None
    credits = wallet_service.get_credits(org_id, db)
    return _render(
        request,
        "checkout.html",
        page_title="Secure Checkout",
        page_sub=f"Complete your credit top-up with {billing.provider_name}",
        payment=payment,
        package=package,
        billing=billing,
        key_id=billing.public_key,
        amount_paise=int(package.price_inr) * 100,
        mode=billing.mode,
        credits=credits,
        sub=sub,
        plan=plan,
        membership=membership,
        settings=settings,
        user=user,
    )


@router.post("/billing/checkout/verify")
def credit_checkout_verify(
    razorpay_order_id: str = Form(""),
    razorpay_payment_id: str = Form(""),
    razorpay_signature: str = Form(""),
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    payment = db.query(Payment).filter(Payment.provider_order_id == razorpay_order_id).first()
    if not payment or payment.org_id != org_id or payment.provider != "razorpay":
        return redirect_with_toast(
            "/billing/wallet", "We could not verify that order.", "bad", "Verification failed"
        )
    if not payments_service.verify_checkout_signature(
        razorpay_order_id, razorpay_payment_id, razorpay_signature, db
    ):
        return redirect_with_toast(
            "/billing/wallet", "The payment signature did not match; no credits were added.", "bad", "Verification failed"
        )
    payments_service.confirm_checkout(db, payment, razorpay_payment_id)
    return redirect_with_toast(
        "/billing/wallet", f"{payment.credits} credits were added to your wallet.", "ok", "Payment successful"
    )


@router.get("/billing/checkout/stripe")
def stripe_checkout_return(
    session_id: str = "",
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    """Return URL for Stripe Checkout: verify the session before granting credits."""
    if not session_id:
        return redirect_with_toast(
            "/billing/wallet", "The checkout session was missing.", "bad", "Checkout incomplete"
        )
    try:
        payment = payments_service.confirm_stripe_checkout(db, session_id, org_id=org_id)
    except payments_service.PaymentError as exc:
        return redirect_with_toast("/billing/wallet", str(exc), "bad", "Checkout failed")
    return redirect_with_toast(
        "/billing/wallet", f"{payment.credits} credits were added to your wallet.", "ok", "Payment successful"
    )


def _sync_subscription_status(db: Session, payload: dict) -> None:
    """Mirror Razorpay subscription lifecycle events onto local subscriptions."""
    entity = ((payload.get("payload") or {}).get("subscription") or {}).get("entity") or {}
    subscription_id = str(entity.get("id") or "")
    status = str(entity.get("status") or "")
    if not subscription_id or not status:
        return
    sub = db.query(Subscription).filter(
        Subscription.razorpay_subscription_id == subscription_id
    ).first()
    if not sub:
        return
    sub.status = {
        "activated": SubStatus.active,
        "charged": SubStatus.active,
        "halted": SubStatus.past_due,
        "cancelled": SubStatus.cancelled,
        "completed": SubStatus.completed,
    }.get(status, sub.status)
    db.commit()


@router.post("/billing/webhook")
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str = Header(None),
    x_razorpay_event_id: str = Header(None, alias="X-Razorpay-Event-Id"),
):
    body = await request.body()
    db = SessionLocal()
    try:
        if not payments_service.verify_webhook_signature(body, x_razorpay_signature or "", db):
            return PlainTextResponse("bad signature", status_code=400)
        try:
            payload = json.loads(body)
        except (TypeError, ValueError, json.JSONDecodeError):
            return PlainTextResponse("bad payload", status_code=400)

        # Header event id wins; Razorpay also sends one in the event envelope.
        result = payments_service.ingest_webhook(db, payload, event_id=x_razorpay_event_id)
        if result.get("status") != "duplicate":
            _sync_subscription_status(db, payload)
    finally:
        db.close()
    return PlainTextResponse("ok")


@router.post("/billing/webhook/stripe")
async def stripe_webhook(
    request: Request,
    stripe_signature: str = Header(None, alias="Stripe-Signature"),
):
    body = await request.body()
    db = SessionLocal()
    try:
        if not payments_service.verify_webhook_signature(
            body, stripe_signature, db, provider_key="stripe"
        ):
            return PlainTextResponse("bad signature", status_code=400)
        try:
            payload = json.loads(body)
        except (TypeError, ValueError, json.JSONDecodeError):
            return PlainTextResponse("bad payload", status_code=400)
        payments_service.ingest_stripe_webhook(db, payload, event_id=payload.get("id"))
    finally:
        db.close()
    return PlainTextResponse("ok")
