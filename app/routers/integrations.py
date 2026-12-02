"""Self-serve API key and webhook endpoint management for workspace owners."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session

from app.auth.api_key import hash_api_key
from app.auth.deps import (
    can_manage_billing,
    current_membership,
    current_org_id,
    require_tenant_owner,
)
from app.auth.security import create_csrf_token
from app.config import settings
from app.db import get_db
from app.models import ApiKey, AuditLog, Membership, WebhookEndpoint
from app.schemas.api import ApiKeyCreatedResponse, WebhookEndpointCreatedResponse
from app.services import billing_state, webhooks

router = APIRouter()


def _render(request: Request, template: str, status_code: int = 200, user=None, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    ctx.setdefault("user", user)
    return HTMLResponse(templates.get_template(template).render(**ctx), status_code=status_code)


def _feature_allowed(db: Session, org_id: int) -> bool:
    ent = billing_state.entitlements(org_id, db)
    return bool(ent["active"] and ent["features"].get("api_access"))


def _denied() -> JSONResponse:
    return JSONResponse(
        {"detail": "API integrations are not available on this plan or billing state"},
        status_code=403,
    )


def _audit(db: Session, actor_id: int, action: str, target: str) -> None:
    db.add(AuditLog(actor_id=actor_id, action=action, target=target, meta={"source": "self_serve"}))


def _active_key_count(db: Session, org_id: int) -> int:
    return (
        db.query(ApiKey)
        .filter(ApiKey.org_id == org_id, ApiKey.revoked_at.is_(None))
        .count()
    )


def _key_limit_reached(db: Session, org_id: int) -> JSONResponse | None:
    """Return 409 when the org already holds the maximum active keys."""
    if _active_key_count(db, org_id) < settings.API_KEYS_MAX_ACTIVE:
        return None
    return JSONResponse(
        {
            "detail": (
                f"Active API key limit reached ({settings.API_KEYS_MAX_ACTIVE}). "
                "Revoke or remove an old key before creating another."
            )
        },
        status_code=409,
    )


def _new_key(db: Session, org_id: int, actor_id: int, name: str) -> tuple[ApiKey, str]:
    raw = "lfk_" + secrets.token_urlsafe(32)
    row = ApiKey(
        org_id=org_id,
        key_hash=hash_api_key(raw),
        name=name.strip() or "API key",
        prefix=raw[:8],
        created_by=actor_id,
    )
    db.add(row)
    db.flush()
    return row, raw


def _api_key_rows(db: Session, org_id: int) -> list[dict]:
    rows = (
        db.query(ApiKey)
        .filter(ApiKey.org_id == org_id)
        .order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
        .all()
    )
    return [
        {
            "id": row.id,
            "name": row.name,
            "prefix": row.prefix,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
            "rotated_at": row.rotated_at.isoformat() if row.rotated_at else None,
            "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
            "status": "revoked" if row.revoked_at else "active",
        }
        for row in rows
    ]


def _webhook_rows(db: Session, org_id: int) -> list[dict]:
    rows = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.org_id == org_id)
        .order_by(WebhookEndpoint.created_at.desc(), WebhookEndpoint.id.desc())
        .all()
    )
    return [
        {
            "id": row.id,
            "name": row.name,
            "url": row.url,
            "events": list(row.events or []),
            "enabled": bool(row.enabled),
        }
        for row in rows
    ]


@router.get("/integrations")
def integrations_page(
    request: Request,
    user=Depends(require_tenant_owner),
    membership: Membership = Depends(current_membership),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    entitlements = billing_state.entitlements(org_id, db)
    plan = entitlements.get("plan")
    feature_allowed = bool(entitlements.get("active") and entitlements.get("features", {}).get("api_access"))
    return _render(
        request,
        "integrations.html",
        status_code=200,
        user=user,
        membership=membership,
        org_id=org_id,
        can_manage=can_manage_billing(user, membership),
        feature_allowed=feature_allowed,
        billing_active=bool(entitlements.get("active")),
        plan=plan,
        credits=entitlements.get("credits"),
        api_keys=_api_key_rows(db, org_id),
        key_limit=settings.API_KEYS_MAX_ACTIVE,
        active_key_count=_active_key_count(db, org_id),
        webhooks=_webhook_rows(db, org_id),
        settings=settings,
        csrf_token=create_csrf_token(request.cookies.get("session") or ""),
    )


@router.get("/team/api-keys")
def list_api_keys(
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    if not _feature_allowed(db, org_id):
        return _denied()
    rows = (
        db.query(ApiKey)
        .filter(ApiKey.org_id == org_id)
        .order_by(ApiKey.created_at.desc())
        .all()
    )
    return {
        "api_keys": [
            {
                "id": row.id,
                "name": row.name,
                "prefix": row.prefix,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
                "rotated_at": row.rotated_at.isoformat() if row.rotated_at else None,
                "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
            }
            for row in rows
        ]
    }


@router.post("/team/api-keys", response_model=ApiKeyCreatedResponse, status_code=201)
def create_api_key(
    name: str = Form(""),
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    if not _feature_allowed(db, org_id):
        return _denied()
    over_limit = _key_limit_reached(db, org_id)
    if over_limit:
        return over_limit
    row, raw = _new_key(db, org_id, user.id, name)
    _audit(db, user.id, "api_key.created", str(row.id))
    db.commit()
    return {"id": row.id, "name": row.name, "prefix": row.prefix, "key": raw}


@router.post("/team/api-keys/{key_id}/rotate", response_model=ApiKeyCreatedResponse)
def rotate_api_key(
    key_id: int,
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    if not _feature_allowed(db, org_id):
        return _denied()
    old = db.query(ApiKey).filter(ApiKey.id == key_id, ApiKey.org_id == org_id).first()
    if not old:
        return JSONResponse({"detail": "API key not found"}, status_code=404)
    if old.revoked_at is None:
        old.revoked_at = datetime.now(timezone.utc)
    else:
        # Rotating an already-revoked key adds a brand-new active key, so the
        # active-key cap applies; rotating a live key is net-zero (revoke + add).
        over_limit = _key_limit_reached(db, org_id)
        if over_limit:
            return over_limit
    old.rotated_at = datetime.now(timezone.utc)
    row, raw = _new_key(db, org_id, user.id, f"{old.name} (rotated)")
    _audit(db, user.id, "api_key.rotated", str(old.id))
    db.commit()
    return {"id": row.id, "name": row.name, "prefix": row.prefix, "key": raw}


@router.post("/team/api-keys/{key_id}/revoke")
def revoke_api_key(
    key_id: int,
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    if not _feature_allowed(db, org_id):
        return _denied()
    row = db.query(ApiKey).filter(ApiKey.id == key_id, ApiKey.org_id == org_id).first()
    if not row:
        return JSONResponse({"detail": "API key not found"}, status_code=404)
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
    _audit(db, user.id, "api_key.revoked", str(row.id))
    db.commit()
    return {"status": "revoked", "id": row.id}


@router.post("/team/api-keys/{key_id}/delete")
def delete_api_key(
    key_id: int,
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    """Permanently remove a key row (revoke first if you need an audit trail)."""
    if not _feature_allowed(db, org_id):
        return _denied()
    row = db.query(ApiKey).filter(ApiKey.id == key_id, ApiKey.org_id == org_id).first()
    if not row:
        return JSONResponse({"detail": "API key not found"}, status_code=404)
    prefix = row.prefix
    db.delete(row)
    _audit(db, user.id, "api_key.deleted", str(key_id))
    db.commit()
    return {"status": "deleted", "id": key_id, "prefix": prefix}


@router.get("/team/webhooks")
def list_webhooks(
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    if not _feature_allowed(db, org_id):
        return _denied()
    rows = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.org_id == org_id)
        .order_by(WebhookEndpoint.created_at.desc())
        .all()
    )
    return {
        "webhooks": [
            {
                "id": row.id,
                "name": row.name,
                "url": row.url,
                "events": row.events or [],
                "enabled": row.enabled,
            }
            for row in rows
        ]
    }


@router.post("/team/webhooks", response_model=WebhookEndpointCreatedResponse, status_code=201)
def create_webhook(
    name: str = Form(""),
    url: str = Form(...),
    events: str = Form(""),
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    if not _feature_allowed(db, org_id):
        return _denied()
    event_list = [item.strip() for item in events.split(",") if item.strip()]
    try:
        row, secret = webhooks.create_endpoint(db, org_id, name, url, event_list)
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=422)
    _audit(db, user.id, "webhook.created", str(row.id))
    db.commit()
    return {"id": row.id, "name": row.name, "url": row.url, "secret": secret}


@router.post("/team/webhooks/{endpoint_id}/delete")
def delete_webhook(
    endpoint_id: int,
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    if not _feature_allowed(db, org_id):
        return _denied()
    row = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.id == endpoint_id, WebhookEndpoint.org_id == org_id)
        .first()
    )
    if not row:
        return JSONResponse({"detail": "Webhook not found"}, status_code=404)
    db.delete(row)
    _audit(db, user.id, "webhook.deleted", str(row.id))
    db.commit()
    return {"status": "deleted", "id": endpoint_id}
