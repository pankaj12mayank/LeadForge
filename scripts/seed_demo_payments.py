"""Seed clearly marked demo transactions for local payment-UI verification.

These rows are for development only. They never grant wallet credits and use
`demo-payment-*` idempotency keys so they can be removed safely with --clear.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings
from app.db import SessionLocal
from app.models import CreditLedger, Organization, Payment, Plan

DEMO_PREFIX = "demo-payment-"
STATUSES = ("captured", "captured", "captured", "failed", "refunded", "created")


def clear(db) -> int:
    keys = [
        row.id for row in db.query(Payment)
        .filter(Payment.idempotency_key.like(f"{DEMO_PREFIX}%"))
        .all()
    ]
    if not keys:
        return 0
    db.query(CreditLedger).filter(CreditLedger.payment_id.in_(keys)).delete(synchronize_session=False)
    db.query(Payment).filter(Payment.id.in_(keys)).delete(synchronize_session=False)
    db.commit()
    return len(keys)


def seed(db, count: int) -> int:
    org = db.query(Organization).order_by(Organization.id).first()
    plans = db.query(Plan).order_by(Plan.price_inr, Plan.id).all()
    if not org or not plans:
        print("Need at least one organization and one plan before seeding payments.")
        return 0

    created = 0
    now = datetime.now(timezone.utc)
    for index in range(count):
        key = f"{DEMO_PREFIX}{index + 1:02d}"
        if db.query(Payment).filter(Payment.idempotency_key == key).first():
            continue

        provider = "razorpay" if index % 2 == 0 else "stripe"
        status = STATUSES[index % len(STATUSES)]
        plan = plans[index % len(plans)]
        db.add(Payment(
            org_id=org.id,
            plan_id=plan.id,
            provider=provider,
            provider_order_id=f"demo_order_{index + 1:02d}",
            provider_payment_id=f"demo_pay_{index + 1:02d}" if status == "captured" else None,
            checkout_url=f"https://checkout.{provider}.test/demo/{index + 1:02d}",
            status=status,
            amount_inr=plan.price_inr,
            currency="INR",
            credits=plan.monthly_credits,
            credits_granted=0,
            idempotency_key=key,
            error="Demo transaction: no gateway was charged." if status == "failed" else None,
            created_at=now - timedelta(days=index * 2),
            updated_at=now - timedelta(days=index * 2),
        ))
        created += 1
    db.commit()
    return created


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=12, help="Number of demo rows (default: 12)")
    parser.add_argument("--clear", action="store_true", help="Remove demo rows instead of adding them")
    args = parser.parse_args()

    if settings.is_prod and not args.clear:
        raise SystemExit(
            "scripts.seed_demo_payments is for local demos only; refusing to run with APP_ENV=prod."
        )

    db = SessionLocal()
    try:
        if args.clear:
            print(f"Removed {clear(db)} demo payment rows")
        else:
            created = seed(db, max(0, args.count))
            print(f"Created {created} demo payment rows; total {db.query(Payment).count()}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
