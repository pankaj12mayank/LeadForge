"""Agency/BYO tenant secret vault (Phase 6). Values are never rendered."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.auth.deps import current_org_id, require_tenant_owner
from app.db import get_db
from app.models import User
from app.responses import redirect_with_toast
from app.services import byo

router = APIRouter()


def _render(request: Request, template: str, user=None, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    ctx.setdefault("user", user)
    return HTMLResponse(templates.get_template(template).render(**ctx))


@router.get("/team/secrets")
def secrets_page(
    request: Request,
    user: User = Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    return _render(
        request,
        "secrets.html",
        user=user,
        names=byo.list_org_secret_names(db, org_id),
        byo_allowed=byo.is_byo_allowed(db, org_id),
        key_mode=byo.settings.KEY_MODE,
    )


@router.post("/team/secrets")
def save_secret(
    key_name: str = Form(...),
    value: str = Form(...),
    user: User = Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    try:
        stored = byo.set_org_secret(db, org_id, key_name, value)
        db.commit()
    except (ValueError, PermissionError) as exc:
        db.rollback()
        return redirect_with_toast("/team/secrets", str(exc), "bad", "Secret not saved")
    return redirect_with_toast(
        "/team/secrets", f"Stored encrypted key: {stored}", "ok", "BYO key saved"
    )


@router.post("/team/secrets/delete")
def remove_secret(
    key_name: str = Form(...),
    user: User = Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    try:
        removed = byo.delete_org_secret(db, org_id, key_name)
        db.commit()
    except (ValueError, PermissionError) as exc:
        db.rollback()
        return redirect_with_toast("/team/secrets", str(exc), "bad", "Delete failed")
    message = "Key deleted." if removed else "Key was not found."
    return redirect_with_toast("/team/secrets", message, "ok", "BYO key")
