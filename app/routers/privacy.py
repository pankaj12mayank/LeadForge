"""Owner privacy center and public legal/compliance pages (Phase 4)."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session

from app.auth.deps import current_org_id, require_tenant_owner
from app.config import settings
from app.db import get_db
from app.models import Organization, PrivacyRequest, PrivacyRequestType, User
from app.responses import redirect_with_toast
from app.services import privacy
from app.services.markdown import render_markdown

router = APIRouter()
_LEGAL_DIR = Path(__file__).resolve().parents[2] / "docs" / "legal"


def _render(request: Request, template: str, status_code: int = 200, user=None, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    ctx.setdefault("user", user)
    return HTMLResponse(templates.get_template(template).render(**ctx), status_code=status_code)


@router.get("/team/privacy")
def privacy_center(
    request: Request,
    user: User = Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    org = db.get(Organization, org_id)
    rows = db.query(PrivacyRequest).filter(PrivacyRequest.org_id == org_id).order_by(
        PrivacyRequest.created_at.desc()
    ).all()
    requests = [{
        "id": row.id,
        "kind": row.kind.value if hasattr(row.kind, "value") else row.kind,
        "subject": row.subject_email or "—",
        "status": row.status.value if hasattr(row.status, "value") else row.status,
        "sla": privacy.sla_state(row),
        "due": row.due_at.strftime("%b %d, %Y") if row.due_at else "",
    } for row in rows]
    return _render(
        request,
        "privacy_center.html",
        user=user,
        org=org,
        requests=requests,
        privacy_email=settings.PRIVACY_EMAIL,
        data_region=settings.DATA_REGION,
        launch_regions=settings.LAUNCH_REGIONS or "global",
        subprocessors_url=settings.SUBPROCESSORS_URL or "/legal/subprocessors",
        dpa_signed=settings.DPA_SIGNED,
    )


@router.post("/team/privacy/requests")
def create_request(
    request: Request,
    kind: str = Form(...),
    subject_email: str = Form(""),
    note: str = Form(""),
    user: User = Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    try:
        row = privacy.create_privacy_request(
            db, org_id=org_id, requested_by=user.id, kind=kind,
            subject_email=subject_email, note=note,
        )
    except ValueError:
        return redirect_with_toast(
            "/team/privacy", "Unknown request type.", "bad", "Request failed"
        )
    db.commit()
    return redirect_with_toast(
        "/team/privacy",
        f"{row.kind.value if hasattr(row.kind, 'value') else row.kind} request logged. Due {row.due_at:%b %d, %Y}.",
        "ok",
        "DSAR created",
    )


@router.get("/team/privacy/requests/{request_id}/download")
def download_request(
    request_id: int,
    user: User = Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    row = db.get(PrivacyRequest, request_id)
    if not row or row.org_id != org_id:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    kind = row.kind.value if hasattr(row.kind, "value") else row.kind
    if kind not in {PrivacyRequestType.access.value, PrivacyRequestType.export.value}:
        return JSONResponse({"detail": "Only access/export requests are downloadable"}, status_code=400)
    org = db.get(Organization, org_id)
    bundle = privacy.access_bundle(db, org, user)
    privacy.complete_privacy_request(db, row)
    db.commit()
    return JSONResponse(
        bundle,
        headers={"Content-Disposition": f'attachment; filename="dsar-{org_id}-{request_id}.json"'},
    )


@router.post("/team/privacy/requests/{request_id}/complete")
def complete_request(
    request_id: int,
    user: User = Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    row = db.get(PrivacyRequest, request_id)
    if not row or row.org_id != org_id:
        return redirect_with_toast("/team/privacy", "Request not found.", "bad", "Request failed")
    result = privacy.complete_privacy_request(db, row)
    db.commit()
    detail = "Request already closed." if result["already_completed"] else "Request completed."
    return redirect_with_toast("/team/privacy", detail, "ok", "DSAR updated")


@router.get("/legal/dpa")
def dpa_page(request: Request):
    return _legal_page(request, "DPA_TEMPLATE.md", "Data Processing Addendum")


@router.get("/legal/subprocessors")
def subprocessors_page(request: Request):
    return _legal_page(request, "SUBPROCESSORS.md", "Subprocessors")


def _legal_page(request: Request, filename: str, title: str) -> HTMLResponse:
    path = _LEGAL_DIR / filename
    body = path.read_text(encoding="utf-8") if path.exists() else "Document pending."
    return _render(
        request,
        "legal_document.html",
        title=title,
        body_html=render_markdown(body),
        privacy_email=settings.PRIVACY_EMAIL,
    )
