from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Form, Header, Request
from fastapi.responses import HTMLResponse, RedirectResponse, PlainTextResponse
from sqlalchemy.orm import Session

from app.auth.deps import current_membership, current_org_id, require_tenant_owner, require_user, can_manage_billing
from app.config import settings
from app.db import SessionLocal, get_db
from app.models import Plan, Subscription, SubStatus
from app.services.integrations import verify_razorpay_signature
from app.services.quota import get_credits
from app.responses import redirect_with_toast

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
):
    db = SessionLocal()
    try:
        sub = (
            db.query(Subscription)
            .filter(Subscription.org_id == org_id)
            .order_by(Subscription.created_at.desc())
            .first()
        )
        plan = db.query(Plan).filter(Plan.code == plan_code).first()
        # Stub: in production create a Razorpay subscription here and redirect to checkout.
        if sub:
            if plan:
                sub.plan_id = plan.id
            sub.status = SubStatus.active
        else:
            if plan:
                db.add(
                    Subscription(
                        org_id=org_id,
                        plan_id=plan.id,
                        status=SubStatus.active,
                        razorpay_subscription_id=f"sub_stub_{org_id}",
                    )
                )
        db.commit()
        plan_name = plan.name if plan else plan_code
    finally:
        db.close()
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
    credits = get_credits(org_id, db)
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
        razorpay_key=settings.RAZORPAY_KEY_ID,
        mode=settings.RAZORPAY_MODE,
        can_manage_billing=can_manage_billing(user, membership),
        user=user,
    )


@router.post("/billing/webhook")
async def razorpay_webhook(request: Request, x_razorpay_signature: str = Header(None)):
    body = await request.body()
    if not verify_razorpay_signature(body, x_razorpay_signature or ""):
        return PlainTextResponse("bad signature", status_code=400)
    payload = json.loads(body)
    event_id = payload.get("event", {}).get("id") if isinstance(payload.get("event"), dict) else None
    db = SessionLocal()
    try:
        from app.models import WebhookEvent

        if event_id:
            existing = db.query(WebhookEvent).filter(WebhookEvent.event_id == str(event_id)).first()
            if existing:
                return PlainTextResponse("ok")
            db.add(WebhookEvent(provider="razorpay", event_id=str(event_id), payload=payload))
        entity = payload.get("payload", {}).get("subscription", {}).get("entity", {})
        sub_id = entity.get("id")
        status = entity.get("status")
        if sub_id:
            sub = db.query(__import__("app.models", fromlist=["Subscription"]).Subscription).filter(
                Subscription.razorpay_subscription_id == sub_id
            ).first()
            if sub:
                sub.status = {
                    "activated": SubStatus.active,
                    "charged": SubStatus.active,
                    "halted": SubStatus.past_due,
                    "cancelled": SubStatus.cancelled,
                    "completed": SubStatus.completed,
                }.get(status, sub.status)
                if status == "charged":
                    from app.services.quota import add_credits
                    plan = db.query(__import__("app.models", fromlist=["Plan"]).Plan).get(sub.plan_id)
                    if plan:
                        add_credits(sub.org_id, plan.monthly_credits, "razorpay charge", db)
                db.commit()
        db.commit()
    finally:
        db.close()
    return PlainTextResponse("ok")
