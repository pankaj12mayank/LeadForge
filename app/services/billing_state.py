"""Authoritative subscription state machine and entitlement evaluation.

All provider webhooks and local expiry checks go through this module so that
status changes are idempotent, auditable and reflected in job entitlements.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    BillingTransition,
    Organization,
    Plan,
    Subscription,
    SubStatus,
    TrialEnrollment,
    User,
)
from app.services.notifications import send_notification

ACTIVE_STATUSES = frozenset({SubStatus.trialing, SubStatus.active})
ALLOWED_TRANSITIONS: dict[SubStatus, frozenset[SubStatus]] = {
    SubStatus.trialing: frozenset({SubStatus.active, SubStatus.past_due, SubStatus.cancelled, SubStatus.expired}),
    SubStatus.active: frozenset({
        SubStatus.past_due, SubStatus.paused, SubStatus.cancelled, SubStatus.expired, SubStatus.completed,
    }),
    SubStatus.past_due: frozenset({
        SubStatus.active, SubStatus.paused, SubStatus.cancelled, SubStatus.expired,
    }),
    SubStatus.paused: frozenset({SubStatus.active, SubStatus.cancelled, SubStatus.expired}),
    SubStatus.cancelled: frozenset({SubStatus.active, SubStatus.trialing}),
    SubStatus.expired: frozenset({SubStatus.active, SubStatus.trialing}),
    SubStatus.completed: frozenset({SubStatus.active}),
}

STATUS_EVENTS = {
    SubStatus.active: "subscription_activated",
    SubStatus.past_due: "dunning_1",
    SubStatus.cancelled: "subscription_canceled",
    SubStatus.expired: "trial_expired",
    SubStatus.paused: "subscription_paused",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_status(value: Any) -> SubStatus | None:
    if isinstance(value, SubStatus):
        return value
    raw = str(value or "").strip().lower()
    raw = {
        "canceled": "cancelled",
        "incomplete_expired": "expired",
        "unpaid": "past_due",
    }.get(raw, raw)
    try:
        return SubStatus(raw)
    except ValueError:
        return None


def _status_text(status: SubStatus | str | None) -> str:
    if status is None:
        return ""
    return status.value if isinstance(status, SubStatus) else str(status)


def current_subscription(db: Session, org_id: int) -> Subscription | None:
    return (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc(), Subscription.id.desc())
        .first()
    )


def _notify(db: Session, sub: Subscription, event: str, *, extra: dict[str, Any] | None = None) -> None:
    org = db.get(Organization, sub.org_id)
    if not org:
        return
    owner = db.get(User, org.owner_id)
    if not owner:
        return
    plan = db.get(Plan, sub.plan_id) if sub.plan_id else None
    context = {
        "workspace_name": org.name,
        "plan_name": plan.name if plan else "Starter",
        "credits": int(plan.monthly_credits or 0) if plan else 0,
        "status": _status_text(sub.status),
        "grace_days": settings.PAYMENT_GRACE_DAYS,
        "billing_url": f"{settings.BASE_URL.rstrip('/')}/billing/portal",
    }
    context.update(extra or {})
    try:
        send_notification(event, owner.email, context, db)
    except Exception:  # noqa: BLE001 - notification must never break billing
        pass


def transition(
    db: Session,
    sub: Subscription,
    to_status: SubStatus | str,
    *,
    reason: str = "provider-event",
    event_id: str | None = None,
    notify: bool = True,
) -> bool:
    """Apply one audited, idempotent state transition. Returns True if changed."""
    target = _as_status(to_status)
    if target is None:
        return False
    source = _as_status(sub.status)
    if source == target:
        db.commit()
        return False
    if source is not None and target not in ALLOWED_TRANSITIONS.get(source, frozenset()):
        # Provider truth wins over a stale local state; log the override.
        reason = f"{reason} (forced from {source.value})"
    idem = event_id or f"state:{sub.id}:{source.value if source else 'none'}:{target.value}:{reason}"
    if db.query(BillingTransition).filter(BillingTransition.idempotency_key == idem).first():
        return False

    sub.status = target
    if target == SubStatus.active:
        sub.grace_until = None
        sub.dunning_stage = 0
    elif target == SubStatus.past_due:
        sub.grace_until = sub.grace_until or _now() + timedelta(days=settings.PAYMENT_GRACE_DAYS)
    elif target in {SubStatus.cancelled, SubStatus.expired, SubStatus.completed}:
        sub.grace_until = None

    db.add(BillingTransition(
        org_id=sub.org_id,
        from_status=source.value if source else None,
        to_status=target.value,
        reason=reason[:255],
        idempotency_key=idem,
        created_at=_now(),
    ))
    db.commit()
    if notify:
        event = STATUS_EVENTS.get(target)
        if event:
            _notify(db, sub, event)
    return True


def trial_will_end(db: Session, sub: Subscription, *, event_id: str | None = None) -> bool:
    if sub.trial_will_end_notified_at:
        return False
    sub.trial_will_end_notified_at = _now()
    db.commit()
    _notify(db, sub, "trial_ending")
    return True


def effective_status(sub: Subscription | None, db: Session | None = None, *, at: datetime | None = None) -> SubStatus | None:
    """Derive current status from dates; does not mutate the database."""
    if not sub:
        return None
    now = at or _now()
    status = _as_status(sub.status)
    if status == SubStatus.trialing and sub.trial_ends_at and sub.trial_ends_at <= now:
        return SubStatus.expired
    if status == SubStatus.active and sub.current_period_end and sub.current_period_end <= now:
        return SubStatus.expired
    if status == SubStatus.past_due and sub.grace_until and sub.grace_until <= now:
        return SubStatus.cancelled
    return status


def enforce_state(db: Session, org_id: int) -> SubStatus | None:
    """Persist date-derived expiry/revocation transitions."""
    sub = current_subscription(db, org_id)
    if not sub:
        return None
    derived = effective_status(sub, db)
    if derived is not None and derived != _as_status(sub.status):
        reason = "trial expired" if derived == SubStatus.expired else "payment grace expired"
        transition(db, sub, derived, reason=reason, notify=True)
        db.refresh(sub)
    return _as_status(sub.status)


def _has_access(sub: Subscription | None, status: SubStatus | None, *, at: datetime | None = None) -> bool:
    if not sub or status is None:
        return False
    if status in ACTIVE_STATUSES:
        return True
    # During the payment grace window customers keep working access.
    if status == SubStatus.past_due:
        return bool(sub.grace_until and sub.grace_until > (at or _now()))
    return False


def is_active(org_id: int, db: Session) -> bool:
    enforce_state(db, org_id)
    sub = current_subscription(db, org_id)
    return _has_access(sub, effective_status(sub, db))


def entitlements(org_id: int, db: Session) -> dict[str, Any]:
    """One entitlement view used by UI, job creation and the worker."""
    from app.services.wallet import get_credits

    enforce_state(db, org_id)
    sub = current_subscription(db, org_id)
    status = effective_status(sub, db)
    plan = db.get(Plan, sub.plan_id) if sub and sub.plan_id else None
    features = dict(plan.features or {}) if plan else {}
    if plan:
        features["code"] = plan.code
    else:
        features.setdefault("code", "starter")
    active = _has_access(sub, status)
    return {
        "status": _status_text(status),
        "active": active,
        "read_only": not active,
        "plan_code": plan.code if plan else "starter",
        "features": features,
        "credits": get_credits(org_id, db),
        "subscription": sub,
        "plan": plan,
    }


def _epoch(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc) if value else None
    except (TypeError, ValueError):
        return None


def sync_stripe_subscription(
    db: Session, entity: dict[str, Any], *, event_id: str | None = None
) -> Subscription | None:
    """Mirror a Stripe subscription object into the local state machine."""
    subscription_id = str(entity.get("id") or "")
    metadata = entity.get("metadata") or {}
    customer_id = entity.get("customer")
    if isinstance(customer_id, dict):
        customer_id = customer_id.get("id")
    sub = None
    if subscription_id:
        sub = db.query(Subscription).filter(Subscription.stripe_subscription_id == subscription_id).first()
    if not sub and customer_id:
        sub = db.query(Subscription).filter(Subscription.stripe_customer_id == str(customer_id)).first()
    org_id = entity.get("client_reference_id") or metadata.get("org_id")
    if not sub and org_id:
        sub = current_subscription(db, int(org_id))

    target = _as_status(entity.get("status"))
    if not target:
        return sub
    if not sub:
        return None

    plan = None
    price_id = ""
    items = ((entity.get("items") or {}).get("data") or [])
    if items and isinstance(items[0], dict):
        price = items[0].get("price") or {}
        if isinstance(price, dict):
            price_id = str(price.get("id") or "")
    if price_id:
        plan = db.query(Plan).filter(
            (Plan.stripe_price_monthly_id == price_id) | (Plan.stripe_price_annual_id == price_id)
        ).first()
    if not plan and metadata.get("plan_code"):
        plan = db.query(Plan).filter(Plan.code == str(metadata["plan_code"])).first()

    sub.stripe_subscription_id = subscription_id or sub.stripe_subscription_id
    sub.stripe_customer_id = str(customer_id) if customer_id else sub.stripe_customer_id
    if plan:
        sub.plan_id = plan.id
    sub.current_period_end = _epoch(entity.get("current_period_end")) or sub.current_period_end
    sub.trial_ends_at = _epoch(entity.get("trial_end")) or sub.trial_ends_at
    sub.cancel_at_period_end = bool(entity.get("cancel_at_period_end"))
    changed = transition(db, sub, target, reason="stripe subscription event", event_id=event_id)
    if changed:
        db.refresh(sub)
    return sub


def bind_customer(db: Session, org_id: int, customer_id: str) -> Subscription:
    sub = current_subscription(db, org_id)
    if not sub:
        raise ValueError("No subscription exists for this organization")
    sub.stripe_customer_id = customer_id
    db.commit()
    return sub


def trial_fingerprint(*, ip: str | None, user_agent: str | None) -> str:
    seed = f"{ip or ''}|{user_agent or ''}|{settings.SECRET_KEY}".encode("utf-8")
    return hashlib.sha256(seed).hexdigest()


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower().strip() if "@" in email else email.lower().strip()


def trial_enrollment_exists(db: Session, email: str, fingerprint: str) -> bool:
    domain = email_domain(email)
    return db.query(TrialEnrollment).filter(
        or_(TrialEnrollment.email_domain == domain, TrialEnrollment.fingerprint_hash == fingerprint)
    ).first() is not None


def record_trial_enrollment(db: Session, org_id: int, email: str, fingerprint: str) -> TrialEnrollment:
    domain = email_domain(email)
    row = TrialEnrollment(
        org_id=org_id,
        email_domain=domain,
        fingerprint_hash=fingerprint,
        created_at=_now(),
    )
    db.add(row)
    db.flush()
    return row


def find_subscription_by_invoice(db: Session, entity: dict[str, Any]) -> Subscription | None:
    subscription_id = str(entity.get("subscription") or "")
    if not subscription_id:
        parent = entity.get("parent") or {}
        details = parent.get("subscription_details") or {}
        subscription_id = str(details.get("subscription") or "")
    if not subscription_id:
        lines = ((entity.get("lines") or {}).get("data") or [])
        if lines and isinstance(lines[0], dict):
            subscription_id = str(lines[0].get("subscription") or "")
    if not subscription_id:
        customer_id = entity.get("customer")
        if isinstance(customer_id, dict):
            customer_id = customer_id.get("id")
        if customer_id:
            return db.query(Subscription).filter(Subscription.stripe_customer_id == str(customer_id)).first()
        return None
    return db.query(Subscription).filter(Subscription.stripe_subscription_id == subscription_id).first()


def add_dunning_stage(db: Session, sub: Subscription, *, event_id: str | None = None) -> int:
    stage = min(3, int(sub.dunning_stage or 0) + 1)
    sub.dunning_stage = stage
    sub.grace_until = sub.grace_until or _now() + timedelta(days=settings.PAYMENT_GRACE_DAYS)
    db.commit()
    event = f"dunning_{stage}"
    _notify(db, sub, event)
    return stage
