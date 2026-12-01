from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Form, Header, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.auth.deps import (
    can_manage_billing, current_membership, current_org_id, require_tenant_owner,
)
from app.config import settings
from app.db import SessionLocal, get_db
from app.models import (
    CreditPackage, Invoice, Organization, Payment, Plan, Subscription, SubStatus,
)
from app.responses import redirect_with_toast
from app.services import billing_state, payments as payments_service
from app.services import wallet as wallet_service
from app.services.plan_catalog import (
    CONTACT_SALES_PLAN_CODE,
    RECOMMENDED_PLAN_CODE,
    active_plans,
)

log = logging.getLogger("leadforge.billing")

router = APIRouter()


def _notify_subscription_activated(db: Session, org_id: int, email: str | None, plan: Plan | None) -> None:
    if not email or not plan:
        return
    try:
        from app.services.notifications import send_notification

        org_row = db.get(Organization, org_id)
        send_notification(
            "subscription_activated",
            email,
            {
                "workspace_name": org_row.name if org_row else "LeadForge workspace",
                "plan_name": plan.name,
                "credits": int(plan.monthly_credits or 0),
            },
            db,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("subscription_activated notification failed: %s", exc)


def _render(request: Request, template: str, status_code: int = 200, user=None, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    ctx.setdefault("user", user)
    return HTMLResponse(
        templates.get_template(template).render(**ctx), status_code=status_code
    )


@router.get("/billing/portal")
def billing_portal(
    request: Request,
    user=Depends(require_tenant_owner),
    membership=Depends(current_membership),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    entitlement = billing_state.entitlements(org_id, db)
    sub = entitlement["subscription"]
    plan = entitlement["plan"]
    plans = active_plans(db)
    packages = (
        db.query(CreditPackage)
        .filter(
            CreditPackage.is_active.is_(True),
            CreditPackage.code.in_(["pack_50", "pack_200", "pack_750"]),
        )
        .order_by(CreditPackage.sort_order.asc(), CreditPackage.id.asc())
        .all()
    )
    invoices = (
        db.query(Invoice)
        .filter(Invoice.org_id == org_id)
        .order_by(Invoice.created_at.desc())
        .limit(25)
        .all()
    )
    credits = wallet_service.get_credits(org_id, db)
    billing = payments_service.billing_config(db, provider_key="stripe")
    gateways = payments_service.configured_gateways(db)
    payments = (
        db.query(Payment)
        .filter(Payment.org_id == org_id)
        .order_by(Payment.created_at.desc())
        .limit(25)
        .all()
    )
    return _render(
        request,
        "portal.html",
        active_page="billing",
        page_title="Billing & Plans",
        page_sub="Manage your global subscription, invoices and credit packs",
        sub=sub,
        plan=plan,
        plans=plans,
        recommended_plan_code=RECOMMENDED_PLAN_CODE,
        contact_sales_plan_code=CONTACT_SALES_PLAN_CODE,
        packages=packages,
        invoices=invoices,
        entitlement=entitlement,
        effective_status=entitlement["status"],
        read_only=entitlement["read_only"],
        credits=credits,
        payments=payments,
        settings=settings,
        billing=billing,
        gateways=gateways,
        razorpay_key=billing.public_key,
        mode=billing.mode,
        can_manage_billing=can_manage_billing(user, membership),
        membership=membership,
        user=user,
    )


@router.post("/billing/subscribe")
def subscribe(
    request: Request,
    plan_code: str = Form("starter"),
    gateway: str = Form(""),
    interval: str = Form("month"),
    user=Depends(require_tenant_owner),
    membership=Depends(current_membership),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    """Start a Stripe subscription; keep Razorpay and free-plan paths additive."""
    plan = db.query(Plan).filter(Plan.code == plan_code, Plan.is_active.is_(True)).first()
    if not plan or plan.code == CONTACT_SALES_PLAN_CODE:
        message = (
            "Enterprise uses custom pricing. Contact sales to activate it."
            if plan else "That plan was not found."
        )
        return redirect_with_toast("/billing/portal", message, "warn", "Plan unavailable")
    paid = int(plan.price_usd_monthly or 0) > 0 or int(plan.price_inr or 0) > 0
    if not paid:
        sub = billing_state.current_subscription(db, org_id)
        if not sub:
            sub = Subscription(org_id=org_id, plan_id=plan.id, status=SubStatus.trialing)
            db.add(sub)
            db.flush()
        sub.plan_id = plan.id
        billing_state.transition(db, sub, SubStatus.active, reason="free plan selected")
        _notify_subscription_activated(db, org_id, user.email, plan)
        return redirect_with_toast("/billing/portal", f"Switched to {plan.name}.", "ok", "Plan updated")

    if (gateway or "").strip().lower() == "razorpay":
        # Preserve the legacy one-time Razorpay flow for existing customers.
        return credit_checkout(
            request,
            plan_id=plan.id,
            gateway=gateway,
            user=user,
            membership=membership,
            org_id=org_id,
            db=db,
        )

    try:
        payment = payments_service.create_subscription_checkout(
            db, org_id, plan, interval=interval, provider_key="stripe"
        )
    except payments_service.PaymentNotConfigured as exc:
        return redirect_with_toast("/billing/portal", str(exc), "warn", "Payments not configured")
    except payments_service.PaymentError as exc:
        return redirect_with_toast("/billing/portal", str(exc), "bad", "Checkout failed")
    return RedirectResponse(payment.checkout_url, status_code=303)


@router.post("/billing/portal/session")
def stripe_billing_portal(
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    """Send the owner to Stripe's self-serve portal for invoices and cancellation."""
    try:
        url = payments_service.create_billing_portal_session(db, org_id)
    except payments_service.PaymentError as exc:
        return redirect_with_toast("/billing/portal", str(exc), "warn", "Billing portal unavailable")
    return RedirectResponse(url, status_code=303)


@router.post("/billing/credits/checkout")
def credit_pack_checkout(
    package_id: int = Form(...),
    gateway: str = Form(""),
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    """Buy a top-up pack without changing the active plan or subscription."""
    package = db.get(CreditPackage, package_id)
    if not package or not package.is_active:
        return redirect_with_toast("/billing/portal", "That credit pack is not available.", "warn", "Pack unavailable")
    try:
        payment = payments_service.create_credit_pack_checkout(
            db, org_id, package, provider_key=(gateway or "").strip().lower() or None
        )
    except payments_service.PaymentNotConfigured as exc:
        return redirect_with_toast("/billing/portal", str(exc), "warn", "Payments not configured")
    except payments_service.PaymentError as exc:
        return redirect_with_toast("/billing/portal", str(exc), "bad", "Checkout failed")
    if payment.checkout_url:
        return RedirectResponse(payment.checkout_url, status_code=303)
    return redirect_with_toast("/billing/portal", "Your credit pack order was created.", "ok", "Order created")


@router.post("/billing/checkout")
def credit_checkout(
    request: Request,
    plan_id: int = Form(...),
    gateway: str = Form(""),
    user=Depends(require_tenant_owner),
    membership=Depends(current_membership),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    plan = db.get(Plan, plan_id)
    if not plan or not plan.is_active or plan.code == CONTACT_SALES_PLAN_CODE:
        return redirect_with_toast(
            "/billing/portal", "That subscription plan is not available.", "warn", "Checkout unavailable"
        )
    if int(plan.price_inr or 0) <= 0:
        sub = (
            db.query(Subscription)
            .filter(Subscription.org_id == org_id)
            .order_by(Subscription.created_at.desc())
            .first()
        )
        if not sub:
            sub = Subscription(org_id=org_id, plan_id=plan.id, status=SubStatus.trialing)
            db.add(sub)
            db.flush()
        sub.plan_id = plan.id
        billing_state.transition(db, sub, SubStatus.active, reason="free plan selected")
        _notify_subscription_activated(db, org_id, user.email, plan)
        return redirect_with_toast("/billing/portal", f"Switched to {plan.name}.", "ok", "Plan updated")

    provider_key = (gateway or "").strip().lower() or None
    try:
        payment = payments_service.create_order(db, org_id, plan, provider_key=provider_key)
    except payments_service.PaymentNotConfigured as exc:
        return redirect_with_toast("/billing/portal", str(exc), "warn", "Payments not configured")
    except payments_service.PaymentError as exc:
        return redirect_with_toast("/billing/portal", str(exc), "bad", "Checkout failed")

    billing = payments_service.billing_config(db, provider_key=payment.provider)
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    active_plan = db.get(Plan, sub.plan_id) if sub else None
    credits = wallet_service.get_credits(org_id, db)
    return _render(
        request,
        "checkout.html",
        active_page="billing",
        page_title="Secure Checkout",
        page_sub=f"Complete your {plan.name} plan payment with {billing.provider_name}",
        payment=payment,
        selected_plan=plan,
        billing=billing,
        key_id=billing.public_key,
        amount_paise=int(plan.price_inr) * 100,
        mode=billing.mode,
        credits=credits,
        sub=sub,
        plan=active_plan,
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
            "/billing/portal", "We could not verify that order.", "bad", "Verification failed"
        )
    if not payments_service.verify_checkout_signature(
        razorpay_order_id, razorpay_payment_id, razorpay_signature, db
    ):
        return redirect_with_toast(
            "/billing/portal", "The payment signature did not match; no plan changes were made.", "bad", "Verification failed"
        )
    payments_service.confirm_checkout(db, payment, razorpay_payment_id)
    plan_obj = db.get(Plan, payment.plan_id) if payment.plan_id else None
    label = f"{plan_obj.name} plan activated" if plan_obj else "Payment successful"
    return redirect_with_toast(
        "/billing/portal", f"{payment.credits} credits added to your workspace.", "ok", label
    )


@router.get("/billing/checkout/stripe")
def stripe_checkout_return(
    session_id: str = "",
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    """Return URL for Stripe Checkout: verify the session before activating the plan."""
    if not session_id:
        return redirect_with_toast(
            "/billing/portal", "The checkout session was missing.", "bad", "Checkout incomplete"
        )
    try:
        payment = payments_service.confirm_stripe_checkout(db, session_id, org_id=org_id)
    except payments_service.PaymentError as exc:
        return redirect_with_toast("/billing/portal", str(exc), "bad", "Checkout failed")
    plan_obj = db.get(Plan, payment.plan_id) if payment.plan_id else None
    label = f"{plan_obj.name} plan activated" if plan_obj else "Payment successful"
    return redirect_with_toast(
        "/billing/portal", f"{payment.credits} credits added to your workspace.", "ok", label
    )


def _sync_subscription_status(db: Session, payload: dict, *, event_id: str | None = None) -> None:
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
    target = {
        "activated": SubStatus.active,
        "charged": SubStatus.active,
        "halted": SubStatus.past_due,
        "cancelled": SubStatus.cancelled,
        "completed": SubStatus.completed,
    }.get(status)
    if target:
        billing_state.transition(
            db, sub, target, reason=f"razorpay {status}", event_id=event_id
        )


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

        result = payments_service.ingest_webhook(db, payload, event_id=x_razorpay_event_id)
        if result.get("status") != "duplicate":
            _sync_subscription_status(db, payload, event_id=x_razorpay_event_id)
        return PlainTextResponse("ok", status_code=200)
    finally:
        db.close()


@router.post("/billing/webhook/stripe")
async def stripe_webhook(
    request: Request,
    stripe_signature: str = Header(None, alias="Stripe-Signature"),
):
    body = await request.body()
    db = SessionLocal()
    try:
        if not payments_service.verify_webhook_signature(
            body, stripe_signature or "", db, provider_key="stripe"
        ):
            return PlainTextResponse("bad signature", status_code=400)
        try:
            payload = json.loads(body)
        except (TypeError, ValueError, json.JSONDecodeError):
            return PlainTextResponse("bad payload", status_code=400)
        payments_service.ingest_stripe_webhook(db, payload, event_id=str(payload.get("id") or "") or None)
        return PlainTextResponse("ok", status_code=200)
    finally:
        db.close()
