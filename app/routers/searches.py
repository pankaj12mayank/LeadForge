from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.auth.deps import current_membership, current_org_id, require_user
from app.config import settings
from app.db import get_db
from app.models import Job, JobStatus, Lead, Membership, Search, User
from app.pagination import paginate, page_url as build_page_url
from app.responses import not_found, redirect_with_toast
from app.services import billing_state
from app.services.quota import get_credits, has_credits
from app.services.rate_limit import check_rate_limit
from app.services.search_utils import (
    active_source_summary, compose_search_query, job_status_context, search_lead_counts,
)

router = APIRouter()

ALLOWED_SCHEDULES = {"0 9 * * *", "0 9 * * 1"}


def _jobs_rate_limited() -> HTMLResponse:
    return HTMLResponse(
        "Job limit reached. Please try again later.",
        status_code=429,
        headers={"Retry-After": "3600"},
    )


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
    q: str | None = None,
    status: str | None = None,
    mode: str | None = None,
    scope: str | None = None,
    page: int = 1,
    per_page: int = 10,
    db: Session = Depends(get_db),
):
    clean_q = (q or "").strip()
    clean_status = (status or "").strip().lower()
    clean_mode = (mode or "").strip().lower()
    clean_scope = (scope or "").strip().lower()

    base_query = db.query(Search).filter(Search.org_id == org_id)
    if clean_q:
        base_query = base_query.filter(Search.query.ilike(f"%{clean_q}%"))
    if clean_mode == "recurring":
        base_query = base_query.filter(Search.is_saved == True)  # noqa: E712
    elif clean_mode == "one_shot":
        base_query = base_query.filter(Search.is_saved == False)  # noqa: E712
    if clean_scope == "mine":
        base_query = base_query.filter(Search.user_id == user.id)
    if clean_status and clean_status != "all":
        try:
            st_enum = JobStatus(clean_status)
            matching_sids = (
                db.query(Job.search_id)
                .filter(Job.org_id == org_id, Job.search_id.isnot(None), Job.status == st_enum)
                .distinct()
            )
            base_query = base_query.filter(Search.id.in_(matching_sids))
        except ValueError:
            clean_status = ""

    query = base_query.order_by(Search.created_at.desc())
    paged = paginate(query, page, per_page)
    searches = paged["rows"]
    search_ids = [s.id for s in searches]

    latest_jobs: dict[int, Job] = {}
    if search_ids:
        all_jobs = (
            db.query(Job)
            .filter(Job.org_id == org_id, Job.search_id.in_(search_ids))
            .order_by(Job.created_at.desc(), Job.id.desc())
            .all()
        )
        for j in all_jobs:
            if j.search_id and j.search_id not in latest_jobs:
                latest_jobs[j.search_id] = j

    creator_ids = {s.user_id for s in searches if s.user_id}
    creators = (
        {u.id: (u.name or u.email) for u in db.query(User).filter(User.id.in_(creator_ids)).all()}
        if creator_ids
        else {}
    )
    lead_counts = search_lead_counts(db, search_ids)

    filters = {"q": clean_q, "status": clean_status, "mode": clean_mode, "scope": clean_scope}
    base_url = build_page_url("/searches", filters)
    credits = get_credits(org_id, db)
    entitlement = billing_state.entitlements(org_id, db)
    sub = entitlement["subscription"]
    plan = entitlement["plan"]

    stats = {
        "total_searches": db.query(Search).filter(Search.org_id == org_id).count(),
        "running_jobs": db.query(Job).filter(
            Job.org_id == org_id, Job.status.in_([JobStatus.running, JobStatus.queued])
        ).count(),
        "completed_jobs": db.query(Job).filter(
            Job.org_id == org_id, Job.status == JobStatus.done
        ).count(),
        "total_leads": db.query(Lead).filter(Lead.org_id == org_id).count(),
    }

    return _render(
        request,
        "searches.html",
        active_page="searches",
        page_title="Searches & Jobs",
        page_sub="Build targeted lead searches, monitor pipeline runs, and inspect delivered contacts",
        searches=searches,
        latest_jobs=latest_jobs,
        creators=creators,
        lead_counts=lead_counts,
        source_summary=active_source_summary(db),
        stats=stats,
        q=clean_q,
        status_filter=clean_status,
        mode_filter=clean_mode,
        scope_filter=clean_scope,
        page=paged["page"],
        total_pages=paged["total_pages"],
        per_page=paged["per_page"],
        range_text=paged["range_text"] + " searches",
        base_url=base_url,
        filters=filters,
        credits=credits,
        sub=sub,
        plan=plan,
        read_only=entitlement["read_only"],
        billing_status=entitlement["status"],
        membership=membership,
        settings=settings,
        user=user,
    )


@router.post("/searches")
def create_search(
    request: Request,
    user=Depends(require_user),
    org_id: int = Depends(current_org_id),
    query: str = Form(""),
    role: str = Form(""),
    location: str = Form(""),
    industry: str = Form(""),
    company_size: str = Form(""),
    target_count: int = Form(10),
    is_saved: str = Form(""),
    schedule_cron: str = Form(""),
    db: Session = Depends(get_db),
):
    final_query, structured = compose_search_query(
        query,
        role=role,
        location=location,
        industry=industry,
        company_size=company_size,
    )
    if not final_query:
        return redirect_with_toast(
            "/searches",
            "Describe your target audience or fill at least one guided filter.",
            "warn",
            "Search query required",
        )

    target_count = max(1, min(target_count, 500))
    if not check_rate_limit(
        db,
        f"jobs:org:{org_id}",
        settings.RATE_LIMIT_JOBS_PER_HOUR,
    ):
        return _jobs_rate_limited()
    if not billing_state.is_active(org_id, db):
        return redirect_with_toast(
            "/billing/portal",
            "Your free trial or subscription has ended. Choose a plan to run new searches.",
            "warn",
            "Billing required",
        )
    if not has_credits(org_id, target_count, db):
        return redirect_with_toast(
            "/searches",
            f"You need {target_count} credits for that search, but your balance is lower.",
            "bad",
            "Insufficient credits",
        )

    recurring = is_saved == "on"
    cron_val = schedule_cron.strip() if recurring and schedule_cron.strip() in ALLOWED_SCHEDULES else None

    search = Search(
        org_id=org_id,
        user_id=user.id,
        query=final_query,
        plan_json=structured or None,
        is_saved=recurring,
        schedule_cron=cron_val,
    )
    db.add(search)
    db.flush()
    job = Job(
        org_id=org_id,
        search_id=search.id,
        type="saved_search" if recurring else "search",
        status=JobStatus.queued,
        run_after=datetime.now(timezone.utc),
        result_summary={"target_count": target_count, "query": final_query},
    )
    db.add(job)
    db.commit()
    return RedirectResponse(url=f"/jobs/{job.id}", status_code=303)


@router.post("/searches/{search_id}/rerun")
def rerun_search(
    request: Request,
    search_id: int,
    target_count: int = Form(10),
    user=Depends(require_user),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    source_search = db.get(Search, search_id)
    if not source_search or source_search.org_id != org_id:
        return not_found(request)

    prev_job = (
        db.query(Job)
        .filter(Job.org_id == org_id, Job.search_id == search_id)
        .order_by(Job.created_at.desc())
        .first()
    )
    default_target = int((prev_job.result_summary or {}).get("target_count") or 10) if prev_job else 10
    final_target = max(1, min(target_count or default_target, 500))

    if not check_rate_limit(
        db,
        f"jobs:org:{org_id}",
        settings.RATE_LIMIT_JOBS_PER_HOUR,
    ):
        return _jobs_rate_limited()
    if not billing_state.is_active(org_id, db):
        return redirect_with_toast(
            "/billing/portal",
            "Your free trial or subscription has ended. Choose a plan to re-run searches.",
            "warn",
            "Billing required",
        )
    if not has_credits(org_id, final_target, db):
        return redirect_with_toast(
            "/searches",
            f"You need {final_target} credits to re-run this search.",
            "bad",
            "Insufficient credits",
        )

    clone = Search(
        org_id=org_id,
        user_id=user.id,
        query=source_search.query,
        plan_json=source_search.plan_json,
        is_saved=False,
    )
    db.add(clone)
    db.flush()
    job = Job(
        org_id=org_id,
        search_id=clone.id,
        type="search",
        status=JobStatus.queued,
        run_after=datetime.now(timezone.utc),
        result_summary={"target_count": final_target, "query": clone.query},
    )
    db.add(job)
    db.commit()
    return RedirectResponse(url=f"/jobs/{job.id}", status_code=303)


@router.post("/jobs/{job_id}/cancel")
def cancel_queued_job(
    request: Request,
    job_id: int,
    user=Depends(require_user),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    job = db.get(Job, job_id)
    if not job or job.org_id != org_id:
        return not_found(request)
    if job.status != JobStatus.queued:
        return redirect_with_toast(f"/jobs/{job_id}", "Only queued jobs can be cancelled.", "info", "Job in progress")
    job.status = JobStatus.failed
    job.error = f"Cancelled by {user.name or user.email}"
    db.commit()
    return redirect_with_toast(f"/jobs/{job_id}", "Queued job was cancelled.", "ok", "Job cancelled")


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
    entitlement = billing_state.entitlements(org_id, db)
    sub = entitlement["subscription"]
    plan = entitlement["plan"]
    ctx = job_status_context(db, job)
    return _render(
        request,
        "job.html",
        active_page="jobs",
        page_title=f"Job #{job.id}",
        page_sub="Live pipeline status, source metrics, and delivered contacts",
        job=job,
        credits=credits,
        sub=sub,
        plan=plan,
        read_only=entitlement["read_only"],
        billing_status=entitlement["status"],
        membership=membership,
        settings=settings,
        user=user,
        **ctx,
    )


@router.get("/searches/{job_id}")
def search_job_alias(job_id: int):
    return RedirectResponse(url=f"/jobs/{job_id}", status_code=307)


@router.get("/jobs/{job_id}/status")
def job_status(
    request: Request,
    job_id: int,
    user=Depends(require_user),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    job = db.get(Job, job_id)
    if not job or job.org_id != org_id:
        return not_found(request)
    ctx = job_status_context(db, job)
    return _render(request, "job_status.html", job=job, settings=settings, user=user, **ctx)
