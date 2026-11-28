from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.auth.deps import current_membership, current_org_id, require_user
from app.config import settings
from app.db import get_db
from app.models import Job, JobStatus, Membership, Plan, Search, Subscription
from app.pagination import paginate, page_url as build_page_url
from app.services.quota import get_credits, has_credits
from app.responses import not_found, redirect_with_toast

router = APIRouter()


def _render(request: Request, template: str, status_code: int = 200, user=None, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    ctx.setdefault("user", user)
    return HTMLResponse(
        templates.get_template(template).render(**ctx), status_code=status_code
    )


@router.get("/searches")
def searches_list(
    request: Request,
    user=Depends(require_user),
    membership: Membership = Depends(current_membership),
    org_id: int = Depends(current_org_id),
    page: int = 1,
    per_page: int = 10,
    db: Session = Depends(get_db),
):
    query = (
        db.query(Search)
        .filter(Search.org_id == org_id)
        .order_by(Search.created_at.desc())
    )
    paged = paginate(query, page, per_page)
    searches = paged["rows"]
    base_url = build_page_url("/searches")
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
        "searches.html",
        active_page="searches",
        page_title="Searches & Jobs",
        page_sub="Launch natural-language lead searches and track live job execution",
        searches=searches,
        page=paged["page"],
        total_pages=paged["total_pages"],
        per_page=paged["per_page"],
        range_text=paged["range_text"] + " searches",
        base_url=base_url,
        filters={},
        credits=credits,
        sub=sub,
        plan=plan,
        membership=membership,
        settings=settings,
        user=user,
    )


@router.post("/searches")
def create_search(
    request: Request,
    user=Depends(require_user),
    org_id: int = Depends(current_org_id),
    query: str = Form(...),
    target_count: int = Form(10),
    db: Session = Depends(get_db),
):
    target_count = max(1, min(target_count, 500))
    if not has_credits(org_id, target_count, db):
        return redirect_with_toast(
            "/searches",
            f"You need {target_count} credits for that search, but your balance is lower.",
            "bad",
            "Insufficient credits",
        )
    search = Search(org_id=org_id, user_id=user.id, query=query)
    db.add(search)
    db.flush()
    job = Job(
        org_id=org_id,
        search_id=search.id,
        type="search",
        status=JobStatus.queued,
        run_after=datetime.now(timezone.utc),
        result_summary={"target_count": target_count},
    )
    db.add(job)
    db.commit()
    return RedirectResponse(url=f"/jobs/{job.id}", status_code=303)


@router.get("/jobs/{job_id}")
def job_page(
    request: Request,
    job_id: int,
    user=Depends(require_user),
    membership: Membership = Depends(current_membership),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    job = db.get(Job, job_id)
    if not job or job.org_id != org_id:
        return not_found(request)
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
        "job.html",
        active_page="jobs",
        page_title=f"Job #{job.id}",
        page_sub="Live pipeline status, metrics, and lead delivery",
        job=job,
        credits=credits,
        sub=sub,
        plan=plan,
        membership=membership,
        settings=settings,
        user=user,
    )


@router.get("/searches/{job_id}")
def search_job_alias(job_id: int):
    return RedirectResponse(url=f"/jobs/{job_id}", status_code=307)


@router.get("/jobs/{job_id}/status")
def job_status(request: Request, job_id: int, user=Depends(require_user), org_id: int = Depends(current_org_id), db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if not job or job.org_id != org_id:
        return not_found(request)
    return _render(request, "job_status.html", job=job, settings=settings, user=user)
