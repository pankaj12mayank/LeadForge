from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.auth.deps import current_membership, current_org_id, require_user
from app.config import settings
from app.db import get_db
from app.models import Lead, Membership, Plan, Search, Subscription
from app.pagination import paginate, page_url as build_page_url
from app.responses import redirect_with_toast, safe_referer_target
from app.services.exporter import iter_csv, iter_xlsx
from app.services.quota import get_credits
from app.services.search_utils import apply_lead_filters, lead_export_rows
from app.services import suppression

router = APIRouter()


def _plan_features(db: Session, org_id: int) -> dict:
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    plan = db.get(Plan, sub.plan_id) if sub else None
    return dict(plan.features or {}) if plan else {}


def _render(request: Request, template: str, status_code: int = 200, user=None, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    ctx.setdefault("user", user)
    return HTMLResponse(
        templates.get_template(template).render(**ctx), status_code=status_code
    )


@router.get("/leads")
def leads_list(
    request: Request,
    user=Depends(require_user),
    membership: Membership = Depends(current_membership),
    org_id: int = Depends(current_org_id),
    q: str | None = None,
    tier: str | None = None,
    status: str | None = None,
    source: str | None = None,
    search_id: int | None = None,
    sort: str = "score",
    page: int = 1,
    per_page: int = 10,
    db: Session = Depends(get_db),
):
    active_search = None
    if search_id is not None:
        candidate = db.get(Search, search_id)
        if candidate and candidate.org_id == org_id:
            active_search = candidate
        else:
            search_id = None

    query = apply_lead_filters(
        db.query(Lead),
        q=q,
        org_id=org_id,
        search_id=search_id,
        tier=tier,
        status=status,
        source=source,
        sort=sort,
    )

    paged = paginate(query, page, per_page)
    leads = paged["rows"]
    total_leads = paged["total"]
    page = paged["page"]
    total_pages = paged["total_pages"]
    per_page = paged["per_page"]
    range_text = paged["range_text"] + " leads"
    filters = {
        "q": q or "",
        "tier": tier or "",
        "status": status or "",
        "source": source or "",
        "search_id": str(search_id) if search_id else "",
        "sort": sort,
    }
    base_url = build_page_url("/leads", filters)

    available_sources = sorted({
        row[0]
        for row in db.query(Lead.source).filter(Lead.org_id == org_id, Lead.source.isnot(None)).distinct().all()
        if row[0]
    })

    credits = get_credits(org_id, db)
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    plan = db.get(Plan, sub.plan_id) if sub else None

    return _render(
        request,
        "leads.html",
        active_page="leads",
        page_title="Leads",
        page_sub=f"{total_leads} leads sourced across your workspace",
        leads=leads,
        total_leads=total_leads,
        active_search=active_search,
        available_sources=available_sources,
        search_id=search_id or "",
        page=page,
        total_pages=total_pages,
        per_page=per_page,
        range_text=range_text,
        base_url=base_url,
        filters=filters,
        q=q or "",
        tier=tier or "",
        status=status or "",
        source=source or "",
        sort=sort,
        settings=settings,
        user=user,
        credits=credits,
        sub=sub,
        plan=plan,
        membership=membership,
    )


@router.post("/leads/bulk")
def bulk_status(
    request: Request,
    org_id: int = Depends(current_org_id),
    ids: list[int] = Form([]),
    status: str = Form(...),
    db: Session = Depends(get_db),
):
    if ids:
        db.query(Lead).filter(Lead.org_id == org_id, Lead.id.in_(ids)).update(
            {Lead.status: status}, synchronize_session=False
        )
        db.commit()
    target_url = safe_referer_target(request, "/leads")
    return redirect_with_toast(target_url, f"Marked as {status}.", "ok", "Status updated")


@router.get("/leads/export")
def export_leads(
    request: Request,
    fmt: str = "xlsx",
    search_id: int | None = None,
    q: str | None = None,
    tier: str | None = None,
    status: str | None = None,
    source: str | None = None,
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    leads = apply_lead_filters(
        db.query(Lead),
        q=q,
        org_id=org_id,
        search_id=search_id,
        tier=tier,
        status=status,
        source=source,
        sort="date",
    ).all()
    features = _plan_features(db, org_id)
    rows, suppressed_count = suppression.filter_leads(
        db,
        org_id,
        lead_export_rows(
            leads,
            db=db,
            signal_addon=bool(features.get("signal_addon")),
        ),
    )
    if fmt == "csv":
        chunks = iter_csv(rows)
        media = "text/csv"
        name = "leads.csv"
    else:
        chunks = iter_xlsx(rows)
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        name = "leads.xlsx"
    return StreamingResponse(
        chunks,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-Suppressed-Leads": str(suppressed_count),
        },
    )
