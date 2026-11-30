"""Canonical tenant wallet service.

All credit mutations go through this module. `app.services.quota` re-exports
the same functions so older imports and call sites keep working unchanged.
"""

from __future__ import annotations

from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import CreditLedger, Payment, Subscription


def get_credits(org_id: int, db: Session) -> int:
    total = db.query(func.coalesce(func.sum(CreditLedger.delta), 0)).filter(
        CreditLedger.org_id == org_id
    ).scalar()
    return int(total or 0)


# Descriptive alias used by templates and the wallet page.
get_balance = get_credits


def get_ledger(org_id: int, db: Session, limit: int | None = None) -> list[CreditLedger]:
    query = db.query(CreditLedger).filter(CreditLedger.org_id == org_id).order_by(CreditLedger.created_at.desc())
    if limit:
        query = query.limit(limit)
    return query.all()


def statement(org_id: int, db: Session, limit: int | None = 50) -> dict[str, object]:
    """Ledger plus payments for the tenant-facing wallet statement."""
    entries = get_ledger(org_id, db, limit)
    payments = (
        db.query(Payment)
        .filter(Payment.org_id == org_id)
        .order_by(Payment.created_at.desc())
        .limit(limit or 50)
        .all()
    )
    return {
        "balance": get_credits(org_id, db),
        "entries": entries,
        "payments": payments,
    }


def plan_monthly_credits(org_id: int, db: Session) -> int:
    from app.models import Plan

    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    if not sub:
        return 0
    plan = db.get(Plan, sub.plan_id)
    return plan.monthly_credits if plan else 0


def has_credits(org_id: int, amount: int, db: Session) -> bool:
    return get_credits(org_id, db) >= amount


def add_credits(
    org_id: int,
    amount: int,
    reason: str,
    db: Session,
    *,
    payment_id: int | None = None,
    idempotency_key: str | None = None,
) -> CreditLedger | None:
    """Add a ledger row.

    With an idempotency key the grant is safe to replay: a second call returns
    the existing row and does not change the balance.
    """
    if amount <= 0:
        return None
    if idempotency_key:
        existing = (
            db.query(CreditLedger)
            .filter(CreditLedger.idempotency_key == idempotency_key)
            .first()
        )
        if existing:
            return existing
    entry = CreditLedger(
        org_id=org_id,
        delta=amount,
        reason=reason,
        payment_id=payment_id,
        idempotency_key=idempotency_key,
    )
    db.add(entry)
    try:
        db.commit()
    except IntegrityError:
        # Concurrent replay of the same webhook/payment.
        db.rollback()
        if idempotency_key:
            return db.query(CreditLedger).filter(
                CreditLedger.idempotency_key == idempotency_key
            ).first()
        raise
    db.refresh(entry)
    return entry


def debit_credits(
    org_id: int,
    amount: int,
    reason: str,
    db: Session,
    *,
    payment_id: int | None = None,
    idempotency_key: str,
) -> CreditLedger | None:
    """Write a signed negative ledger row exactly once."""
    if amount <= 0:
        return None
    existing = (
        db.query(CreditLedger)
        .filter(CreditLedger.idempotency_key == idempotency_key)
        .first()
    )
    if existing:
        return existing
    entry = CreditLedger(
        org_id=org_id,
        delta=-amount,
        reason=reason,
        payment_id=payment_id,
        idempotency_key=idempotency_key,
    )
    db.add(entry)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return db.query(CreditLedger).filter(
            CreditLedger.idempotency_key == idempotency_key
        ).first()
    db.refresh(entry)
    return entry


def grant_payment_credits(
    db: Session,
    payment: Payment,
    *,
    idempotency_key: str | None = None,
) -> int:
    """Grant credits for a captured payment exactly once.

    Returns the number of credits held by this wallet after the grant.
    """
    key = idempotency_key or f"payment:{payment.provider_payment_id or payment.id}"
    amount = int(payment.credits or 0)
    if amount <= 0:
        return payment.credits_granted or 0
    existing = (
        db.query(CreditLedger)
        .filter(CreditLedger.idempotency_key == key)
        .first()
    )
    if existing:
        if payment.credits_granted != amount:
            payment.credits_granted = amount
            db.commit()
        return amount
    add_credits(
        payment.org_id,
        amount,
        f"payment {payment.provider_payment_id or payment.id}",
        db,
        payment_id=payment.id,
        idempotency_key=key,
    )
    payment.credits_granted = amount
    db.commit()
    return amount


def reverse_payment_credits(db: Session, payment: Payment, *, idempotency_key: str) -> int:
    """Reverse previously granted credits after a refund, exactly once."""
    amount = int(payment.credits_granted or 0)
    if amount <= 0:
        return 0
    existing = (
        db.query(CreditLedger)
        .filter(CreditLedger.idempotency_key == idempotency_key)
        .first()
    )
    if existing:
        return amount
    debit_credits(
        payment.org_id,
        amount,
        f"refund {payment.provider_payment_id or payment.id}",
        db,
        payment_id=payment.id,
        idempotency_key=idempotency_key,
    )
    payment.credits_granted = 0
    db.commit()
    return amount


def reserve_credits(
    org_id: int,
    amount: int,
    reason: str,
    db: Session,
    job_id: int | None = None,
) -> None:
    """Reserve credits once per job with a row lock and a unique ledger key."""
    if amount <= 0:
        return
    key = f"job:{job_id}:reservation" if job_id else None
    if key:
        existing = (
            db.query(CreditLedger).filter(CreditLedger.idempotency_key == key).first()
        )
        if existing:
            return
    # Serialize concurrent reservations for the same organization.
    db.execute(text("SELECT id FROM organizations WHERE id = :id FOR UPDATE"), {"id": org_id})
    if not has_credits(org_id, amount, db):
        raise ValueError(f"Insufficient credits: need {amount}, have {get_credits(org_id, db)}")
    entry = CreditLedger(
        org_id=org_id,
        delta=-amount,
        reason=reason,
        job_id=job_id,
        idempotency_key=key,
    )
    db.add(entry)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if key and db.query(CreditLedger).filter(CreditLedger.idempotency_key == key).first():
            return
        raise
    db.refresh(entry)


def refund_credits(
    org_id: int,
    amount: int,
    reason: str,
    db: Session,
    job_id: int | None = None,
) -> None:
    if amount <= 0:
        return
    key = f"job:{job_id}:refund" if job_id else None
    if key and db.query(CreditLedger).filter(CreditLedger.idempotency_key == key).first():
        return
    entry = CreditLedger(
        org_id=org_id,
        delta=amount,
        reason=reason,
        job_id=job_id,
        idempotency_key=key,
    )
    db.add(entry)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if key and db.query(CreditLedger).filter(CreditLedger.idempotency_key == key).first():
            return
        raise


def subscription_active(org_id: int, db: Session) -> bool:
    """Compatibility wrapper around the authoritative billing state machine."""
    from app.services.billing_state import is_active

    return is_active(org_id, db)
