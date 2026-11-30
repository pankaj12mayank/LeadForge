"""Agency/BYO tier: encrypted tenant-owned provider credentials.

Secrets are Fernet-encrypted at rest using the deployment key; only key names
are rendered. Tenant keys override platform keys only when `KEY_MODE=byo` and
the tenant's plan explicitly allows `byo_keys`.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.config import settings
from app.models import OrgSecret, Plan, Subscription
from app.services.crypto import decrypt_secret, encrypt_secret


def plan_features(db: Session, org_id: int) -> dict:
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    plan = db.get(Plan, sub.plan_id) if sub else None
    return dict(plan.features or {}) if plan else {}


def is_byo_allowed(db: Session, org_id: int) -> bool:
    return settings.KEY_MODE == "byo" and bool(plan_features(db, org_id).get("byo_keys"))


def _normalized(name: str) -> str:
    key = (name or "").strip().lower().replace("-", "_")
    if not key or len(key) > 128:
        raise ValueError("Invalid key name")
    return key


def set_org_secret(db: Session, org_id: int, key_name: str, value: str) -> str:
    """Store or replace one tenant secret; returns the masked name for UI."""
    if not is_byo_allowed(db, org_id):
        raise PermissionError("BYO keys are not enabled for this workspace")
    key = _normalized(key_name)
    if not value or len(value) > 4096:
        raise ValueError("Invalid secret value")
    row = db.query(OrgSecret).filter(
        OrgSecret.org_id == org_id, OrgSecret.key_name == key
    ).first()
    if row:
        row.encrypted_value = encrypt_secret(value)
    else:
        db.add(OrgSecret(
            org_id=org_id, key_name=key, encrypted_value=encrypt_secret(value)
        ))
    db.flush()
    return key


def list_org_secret_names(db: Session, org_id: int) -> list[str]:
    return [
        row.key_name
        for row in db.query(OrgSecret.key_name)
        .filter(OrgSecret.org_id == org_id)
        .order_by(OrgSecret.key_name)
        .all()
    ]


def delete_org_secret(db: Session, org_id: int, key_name: str) -> bool:
    if not is_byo_allowed(db, org_id):
        raise PermissionError("BYO keys are not enabled for this workspace")
    deleted = db.query(OrgSecret).filter(
        OrgSecret.org_id == org_id,
        OrgSecret.key_name == _normalized(key_name),
    ).delete(synchronize_session=False)
    db.flush()
    return bool(deleted)


def org_provider_keys(db: Session | None, org_id: int | None) -> dict[str, str]:
    """Decrypted tenant key map for provider resolution. Empty when not BYO."""
    if db is None or org_id is None or not is_byo_allowed(db, org_id):
        return {}
    rows = db.query(OrgSecret).filter(OrgSecret.org_id == org_id).all()
    return {
        row.key_name: value
        for row in rows
        if (value := decrypt_secret(row.encrypted_value))
    }
