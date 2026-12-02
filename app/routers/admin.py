from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import func, or_

from app.auth.deps import require_admin
from app.config import settings
from app.db import get_db
from app.models import (
    AuditLog, BlogPost, CreditLedger, CreditPackage, EmailTemplate, Job, JobStatus, Lead,
    Membership, Organization, NotificationSetting, Payment, Plan, ProviderConfig,
    Search, Subscription, SubStatus, User, WebhookEvent,
)
from app.pagination import normalize_page, paginate, page_url as build_page_url
from app.services.cms import field_specs, get_cms, nested_update, parse_field, save_group
from app.services.exporter import iter_csv, iter_xlsx
from app.services.markdown import render_markdown
from app.services.crypto import encrypt_secret
from app.services.notifications import (
    DEFAULT_EVENTS, ensure_notification_defaults, get_events, get_templates,
    render_template, smtp_config, variables_for,
)
from app.services import payments as payments_service
from app.services.plan_catalog import (
    CANONICAL_PLAN_CODES,
    CONTACT_SALES_PLAN_CODE,
    RECOMMENDED_PLAN_CODE,
)
from app.services.provider_tests import (
    fetch_models,
    test_provider,
    validate_external_url,
    validate_provider_endpoint,
)
from app.services.provider_vault import (
    AI_PROVIDER_KINDS, PAYMENT_PROVIDER_KINDS, _SECRET_CONFIG_KEYS,
    ensure_provider_defaults, is_ai_provider, is_email_provider, is_lead_provider,
    is_payment_provider, provider_view, resolve_default_llm,
)
from app.services.quota import add_credits, get_credits, has_credits
from app.services.search_utils import (
    active_source_summary, apply_lead_filters, compose_search_query,
    job_status_context, lead_export_rows, search_lead_counts,
)
from app.responses import not_found, redirect_with_toast, safe_referer_target, toast_payload

router = APIRouter()

# Legacy INR top-ups seeded by the first payments migration. They are not part
# of the published catalog: migration l5m6n7o8p9q0 already deactivates them,
# the portal only sells active packs, and this filter keeps them out of the
# admin editor so they never resurface in the UI.
LEGACY_PACK_CODES = ("starter_pack", "growth_pack", "scale_pack")


def _render(request: Request, template: str, status_code: int = 200, user=None, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    ctx.setdefault("user", user)
    return HTMLResponse(
        templates.get_template(template).render(**ctx), status_code=status_code
    )


def _audit(db: Session, actor_id: int | None, action: str, target: str | None = None, meta: dict | None = None):
    db.add(AuditLog(actor_id=actor_id, action=action, target=target, meta=meta or {}))


# ── CMS helpers ───────────────────────────────────────────────────────────

_CMS_GROUP_META = {
    "site": ("Brand & Site", "Identity, contact details and the global footer note."),
    "seo": ("SEO & Social", "Search metadata, social preview image and social handle."),
    "geo": ("GEO / AI Answers", "Factual answers and FAQs used by search engines and AI assistants."),
    "hero": ("Hero Section", "Headline, subheading and the two call-to-action buttons."),
    "proof": ("Proof Strip", "Short credibility stats shown near the top of the landing page."),
    "problem": ("Problem Section", "The pain points this product solves."),
    "features": ("Features Section", "Capability cards and their short descriptions."),
    "comparison": ("Comparison Section", "Traditional tools versus LeadForge."),
    "steps": ("How It Works", "The numbered steps from query to exported list."),
    "answers": ("Answer Section", "The concise answer block for humans and machines."),
    "faq": ("FAQ Section", "Common questions and answers for prospects."),
    "final_cta": ("Final CTA", "Closing call-to-action block at the bottom of the page."),
    "blog": ("Blog Section", "Heading and subheading for the public blog index."),
    "legal": ("Legal Pages", "Privacy policy and terms copy shown at /privacy and /terms."),
    "footer": ("Footer", "Footer blurb, links and copyright line."),
}


def _cms_groups(content: dict) -> list[dict]:
    """Group flattened field specs by the first segment of their dotted key."""
    grouped: dict[str, list[dict]] = {}
    for spec in field_specs(content):
        group_key = spec["key"].split(".", 1)[0]
        field = dict(spec)
        raw = field.get("value")
        if field["kind"] == "lines":
            field["raw"] = "\n".join(str(item) for item in (raw or []))
        elif field["kind"] == "json":
            field["raw"] = json.dumps(raw, indent=2, ensure_ascii=False)
            if isinstance(raw, list) and raw and isinstance(raw[0], dict):
                field["item_keys"] = list(raw[0].keys())
                field["item_count"] = len(raw)
            else:
                field["item_keys"] = []
                field["item_count"] = len(raw or [])
        else:
            field["raw"] = "" if raw is None else str(raw)
        grouped.setdefault(group_key, []).append(field)

    groups = []
    for key, fields in grouped.items():
        title, description = _CMS_GROUP_META.get(key, (key.replace("_", " ").title(), "Editable content for this section."))
        groups.append({"key": key, "title": title, "description": description, "fields": fields})
    return groups


# ── Blog helpers ──────────────────────────────────────────────────────────

def _slugify(value: str) -> str:
    """Lowercase, turn runs of non-alphanumerics into hyphens and trim edges."""
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower()).strip("-")
    return slug or "post"


def _unique_slug(db: Session, base: str, exclude_id: int | None = None) -> str:
    slug = base
    suffix = 2
    while True:
        query = db.query(BlogPost.id).filter(BlogPost.slug == slug)
        if exclude_id is not None:
            query = query.filter(BlogPost.id != exclude_id)
        if query.first() is None:
            return slug
        slug = f"{base}-{suffix}"
        suffix += 1


def _blog_form_data(form) -> dict:
    publish_action = form.get("publish_action")
    if publish_action is not None:
        published = str(publish_action).lower() == "publish"
    else:
        published = str(form.get("is_published", "")).lower() in {"1", "on", "true", "yes"}
    return {
        "title": str(form.get("title") or "").strip(),
        "slug": str(form.get("slug") or "").strip(),
        "excerpt": str(form.get("excerpt") or ""),
        "body": str(form.get("body") or ""),
        "cover_url": str(form.get("cover_url") or "").strip() or None,
        "author": str(form.get("author") or "").strip() or "LeadForge Team",
        "tags": [tag.strip() for tag in str(form.get("tags") or "").split(",") if tag.strip()],
        "meta_title": str(form.get("meta_title") or "").strip() or None,
        "meta_description": str(form.get("meta_description") or "").strip() or None,
        "is_published": published,
    }


# ── Overview ──────────────────────────────────────────────────────────────

@router.get("/admin")
def admin_overview(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    users = db.query(User).count()
    orgs = db.query(Organization).count()
    jobs_today = db.query(Job).filter(Job.created_at >= now - timedelta(days=1)).count()
    jobs_failed = db.query(Job).filter(Job.status == JobStatus.failed).count()
    jobs_done = db.query(Job).filter(Job.status == JobStatus.done).count()
    jobs_running = db.query(Job).filter(Job.status == JobStatus.running).count()
    jobs_queued = db.query(Job).filter(Job.status == JobStatus.queued).count()
    total_jobs = db.query(Job).count()
    failure_rate = round((jobs_failed / total_jobs * 100) if total_jobs else 0, 1)

    # MRR from active subscriptions
    active_subs = (
        db.query(Subscription, Plan)
        .join(Plan, Subscription.plan_id == Plan.id)
        .filter(Subscription.status == SubStatus.active)
        .all()
    )
    mrr = sum(p.price_inr for _, p in active_subs)

    # 3D Donut segments for jobs by status
    donut_legend = []
    if total_jobs > 0:
        pct_done = round(jobs_done / total_jobs * 100)
        pct_run = round(jobs_running / total_jobs * 100)
        pct_fail = round(jobs_failed / total_jobs * 100)
        pct_queue = max(0, 100 - pct_done - pct_run - pct_fail)
        
        offset = 0
        donut_legend = [
            {"label": "Done", "value": jobs_done, "color": "var(--ok)", "pct": pct_done, "offset": offset},
            {"label": "Running", "value": jobs_running, "color": "var(--acc2)", "pct": pct_run, "offset": offset + pct_done},
            {"label": "Failed", "value": jobs_failed, "color": "var(--bad)", "pct": pct_fail, "offset": offset + pct_done + pct_run},
            {"label": "Queued", "value": jobs_queued, "color": "var(--warn)", "pct": pct_queue, "offset": offset + pct_done + pct_run + pct_fail},
        ]
    elif jobs_done or jobs_queued:
        donut_legend = [{"label": "Queued", "value": jobs_queued or 1, "color": "var(--warn)", "pct": 100, "offset": 0}]

    # 3D Bar chart: New signups per month (past 6 months)
    signups_bars = []
    for i in range(5, -1, -1):
        m_start = now - timedelta(days=(i + 1) * 30)
        m_end = now - timedelta(days=i * 30)
        u_count = db.query(User).filter(User.created_at >= m_start, User.created_at < m_end).count()
        lbl = (now - timedelta(days=i * 30)).strftime('%b')
        h = min(140, max(16, u_count * 20)) if u_count > 0 else 14
        signups_bars.append({
            "h": h,
            "tip": f"{lbl}: {u_count} signups",
            "label": lbl,
            "c": "var(--acc)",
            "delay": round((5 - i) * 0.1, 2),
        })

    # Revenue line chart from real, successful Payment rows (no sample data).
    revenue_months = payments_service.payment_metrics(db)["by_month"]
    peak = max([month["amount"] for month in revenue_months] or [0]) or 1
    points = []
    for index, month in enumerate(revenue_months):
        x = 60 + index * 92
        y = 190 - int(month["amount"] / peak * 140)
        points.append({"x": x, "y": y, "w": month["label"], "t": f"₹{month['amount']:,}"})
    line_d = " ".join(
        f"{'M' if index == 0 else 'L'} {point['x']},{point['y']}"
        for index, point in enumerate(points)
    )
    area_d = f"M {points[0]['x']},210 " + " ".join(
        f"L {point['x']},{point['y']}" for point in points
    ) + f" L {points[-1]['x']},210 Z"
    mrr_line = {
        "points": points,
        "line_d": line_d,
        "area_d": area_d,
        "grid": [
            {"y": 50, "ty": 54, "l": f"₹{peak:,}"},
            {"y": 120, "ty": 124, "l": f"₹{peak // 2:,}"},
            {"y": 190, "ty": 194, "l": "₹0"},
        ],
    }

    # Needs attention list (failed jobs)
    needs_attention = (
        db.query(Job)
        .filter(Job.status == JobStatus.failed)
        .order_by(Job.created_at.desc())
        .limit(5)
        .all()
    )

    # 4 Stat cards with sparklines
    stats = [
        {
            "l": "Total MRR",
            "v": f"₹{mrr:,}" if mrr else "₹0",
            "pts": "2,26 18,22 34,24 50,14 66,16 82,6",
            "c": "var(--ok)",
            "n": "from active subscriptions",
        },
        {
            "l": "Active orgs",
            "v": str(orgs),
            "pts": "2,24 18,20 34,22 50,16 66,12 82,8",
            "c": "var(--acc)",
            "n": f"{users} registered users",
        },
        {
            "l": "Failure rate",
            "v": f"{failure_rate}%",
            "pts": "2,12 18,16 34,14 50,22 66,20 82,26",
            "c": "var(--bad)" if failure_rate > 10 else "var(--ok)",
            "n": f"{jobs_failed} failed of {total_jobs} total",
        },
        {
            "l": "Jobs today",
            "v": str(jobs_today),
            "pts": "2,26 18,22 34,18 50,20 66,12 82,8",
            "c": "var(--acc2)",
            "n": "runs executed past 24h",
        },
    ]

    return _render(
        request,
        "admin/overview.html",
        active_page="overview",
        page_title="Overview",
        page_sub="LeadForge system metrics, MRR, and platform health",
        users=users,
        orgs=orgs,
        mrr=mrr,
        jobs_today=jobs_today,
        failure_rate=failure_rate,
        jobs_done=jobs_done,
        jobs_running=jobs_running,
        jobs_queued=jobs_queued,
        stats=stats,
        donut_legend=donut_legend,
        signups_bars=signups_bars,
        mrr_line=mrr_line,
        needs_attention=needs_attention,
        settings=settings,
        user=user,
    )


# ── Users / Orgs ──────────────────────────────────────────────────────────

@router.get("/admin/users")
def admin_users(
    request: Request,
    user=Depends(require_admin),
    q: str | None = None,
    plan_filter: str | None = None,
    page: int = 1,
    per_page: int = 10,
    db: Session = Depends(get_db),
):
    query = db.query(User).order_by(User.created_at.desc())
    if q:
        like = f"%{q}%"
        query = query.filter((User.name.ilike(like)) | (User.email.ilike(like)))

    if plan_filter and plan_filter != "all":
        matching_plan = db.query(Plan).filter(func.lower(Plan.name) == plan_filter.lower()).first()
        if matching_plan:
            matching_org_ids = [
                s.org_id for s in db.query(Subscription).filter(Subscription.plan_id == matching_plan.id).all()
            ]
            matching_user_ids = [
                m.user_id for m in db.query(Membership).filter(Membership.org_id.in_(matching_org_ids)).all()
            ]
            query = query.filter(User.id.in_(matching_user_ids))

    paging = paginate(query, page, per_page)
    users = paging["rows"]
    total_users = paging["total"]
    page = paging["page"]
    total_pages = paging["total_pages"]
    per_page = paging["per_page"]

    orgs = db.query(Organization).all()
    plans = db.query(Plan).all()
    org_credits = {}
    org_plan = {}
    for o in orgs:
        sub = (
            db.query(Subscription)
            .filter(Subscription.org_id == o.id)
            .order_by(Subscription.created_at.desc())
            .first()
        )
        plan = db.get(Plan, sub.plan_id) if sub else None
        org_credits[o.id] = get_credits(o.id, db)
        org_plan[o.id] = plan.name if plan else "trial"

    return _render(
        request,
        "admin/users.html",
        active_page="users",
        page_title="Users & Organizations",
        page_sub=f"{total_users} registered users across {len(orgs)} organizations",
        users=users,
        total_users=total_users,
        page=page,
        total_pages=total_pages,
        per_page=per_page,
        range_text=paging["range_text"],
        base_url=build_page_url("/admin/users", {"q": q, "plan_filter": plan_filter}),
        filters={"q": q or "", "plan_filter": plan_filter or ""},
        q=q or "",
        plan_filter=plan_filter or "all",
        orgs=orgs,
        plans=plans,
        org_credits=org_credits,
        org_plan=org_plan,
        settings=settings,
        user=user,
        db=db,
    )


@router.post("/admin/users/{uid}/toggle")
def admin_toggle_user(
    request: Request,
    uid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    u = db.get(User, uid)
    if not u:
        return not_found(request)
    u.is_active = not u.is_active
    _audit(db, user.id, "toggle_user", str(uid), {"is_active": u.is_active})
    db.commit()
    target_url = safe_referer_target(request, "/admin/users")
    return redirect_with_toast(target_url, "", "ok", "User updated")


@router.post("/admin/orgs/{oid}/toggle")
def admin_toggle_org(
    request: Request,
    oid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    o = db.get(Organization, oid)
    if not o:
        return not_found(request)
    # Deactivate all users in org
    for m in o.memberships:
        m.user.is_active = not m.user.is_active
    _audit(db, user.id, "toggle_org", str(oid), {})
    db.commit()
    target_url = safe_referer_target(request, "/admin/users")
    return redirect_with_toast(target_url, "", "ok", "Org updated")


@router.post("/admin/orgs/{oid}/credits")
def admin_grant_credits(
    request: Request,
    oid: int,
    amount: int = Form(...),
    reason: str = Form("manual grant"),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    add_credits(oid, amount, reason, db)
    _audit(db, user.id, "grant_credits", str(oid), {"amount": amount, "reason": reason})
    db.commit()
    target_url = safe_referer_target(request, "/admin/users")
    return redirect_with_toast(target_url, "", "ok", "Credits granted")


@router.post("/admin/orgs/{oid}/plan")
def admin_change_plan(
    request: Request,
    oid: int,
    plan_code: str = Form(...),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == oid)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    plan = db.query(Plan).filter(Plan.code == plan_code).first()
    if not sub or not plan:
        return not_found(request)
    sub.plan_id = plan.id
    _audit(db, user.id, "change_plan", str(oid), {"plan": plan_code})
    db.commit()
    target_url = safe_referer_target(request, "/admin/users")
    return redirect_with_toast(target_url, "", "ok", "Plan changed")


# ── Jobs ──────────────────────────────────────────────────────────────────

@router.get("/admin/jobs")
def admin_jobs(
    request: Request,
    user=Depends(require_admin),
    page: int = 1,
    per_page: int = 10,
    status: str | None = None,
    q: str | None = None,
    org_id: str | None = None,
    db: Session = Depends(get_db),
):
    status_filter = (status or "").strip().lower()
    clean_q = (q or "").strip()
    org_id_int = int(org_id) if (org_id or "").strip().isdigit() else None

    query = db.query(Job).order_by(Job.created_at.desc())
    if status_filter and status_filter != "all":
        try:
            query = query.filter(Job.status == JobStatus(status_filter))
        except ValueError:
            status_filter = ""
    if org_id_int is not None:
        query = query.filter(Job.org_id == org_id_int)
    if clean_q:
        like = f"%{clean_q}%"
        matching_org_ids = db.query(Organization.id).filter(Organization.name.ilike(like))
        conditions = [
            Job.error.ilike(like),
            Job.search.has(Search.query.ilike(like)),
            Job.org_id.in_(matching_org_ids),
        ]
        cleaned_id = clean_q.lstrip("#")
        if cleaned_id.isdigit():
            conditions.append(Job.id == int(cleaned_id))
        query = query.filter(or_(*conditions))

    paging = paginate(query, page, per_page)
    jobs = paging["rows"]
    all_orgs = db.query(Organization).order_by(Organization.name.asc()).all()
    orgs = {o.id: o.name for o in all_orgs}
    search_ids = [j.search_id for j in jobs if j.search_id]
    lead_counts = search_lead_counts(db, search_ids)

    job_stats = {
        "total": db.query(Job).count(),
        "queued": db.query(Job).filter(Job.status == JobStatus.queued).count(),
        "running": db.query(Job).filter(Job.status == JobStatus.running).count(),
        "done": db.query(Job).filter(Job.status == JobStatus.done).count(),
        "failed": db.query(Job).filter(Job.status == JobStatus.failed).count(),
    }
    filters = {"status": status_filter, "q": clean_q, "org_id": str(org_id_int) if org_id_int else ""}

    return _render(
        request,
        "admin/jobs.html",
        active_page="jobs",
        page_title="Jobs Monitor",
        page_sub=f"Monitoring background sourcing and enrichment jobs across {len(orgs)} organizations",
        jobs=jobs,
        orgs=orgs,
        all_orgs=all_orgs,
        lead_counts=lead_counts,
        job_stats=job_stats,
        q=clean_q,
        org_id_filter=org_id_int or "",
        page=paging["page"],
        total_pages=paging["total_pages"],
        per_page=paging["per_page"],
        range_text=paging["range_text"],
        base_url=build_page_url("/admin/jobs", filters),
        filters=filters,
        status_filter=status_filter,
        settings=settings,
        user=user,
    )


@router.get("/admin/jobs/{jid}")
def admin_job_detail(
    request: Request,
    jid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    job = db.get(Job, jid)
    if not job:
        return not_found(request)
    org = db.get(Organization, job.org_id)
    ctx = job_status_context(db, job)
    return _render(
        request,
        "admin/job_detail.html",
        active_page="jobs",
        page_title=f"Job #{job.id}",
        page_sub=f"Organization: {org.name if org else f'Org #{job.org_id}'}",
        job=job,
        org=org,
        settings=settings,
        user=user,
        **ctx,
    )


@router.get("/admin/jobs/{jid}/status")
def admin_job_status(
    request: Request,
    jid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    job = db.get(Job, jid)
    if not job:
        return not_found(request)
    ctx = job_status_context(db, job)
    return _render(
        request,
        "admin/job_status_card.html",
        job=job,
        settings=settings,
        user=user,
        **ctx,
    )


@router.post("/admin/jobs/{jid}/retry")
def admin_retry_job(
    request: Request,
    jid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    j = db.get(Job, jid)
    if not j:
        return not_found(request)
    j.status = JobStatus.queued
    j.locked_at = None
    j.run_after = datetime.now(timezone.utc)
    j.error = None
    _audit(db, user.id, "retry_job", str(jid), {})
    db.commit()
    target_url = safe_referer_target(request, "/admin/jobs")
    return redirect_with_toast(target_url, "", "ok", "Job retried")


@router.post("/admin/jobs/{jid}/cancel")
def admin_cancel_job(
    request: Request,
    jid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    j = db.get(Job, jid)
    if not j:
        return not_found(request)
    j.status = JobStatus.failed
    j.error = "cancelled by admin"
    _audit(db, user.id, "cancel_job", str(jid), {})
    db.commit()
    target_url = safe_referer_target(request, "/admin/jobs")
    return redirect_with_toast(target_url, "", "ok", "Job cancelled")


@router.post("/admin/jobs/clear")
def admin_clear_jobs(
    request: Request,
    scope: str = Form("terminal"),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Clear job history. Terminal jobs are cleared by default; `all` is explicit."""
    query = db.query(Job)
    if scope != "all":
        query = query.filter(Job.status.in_([JobStatus.done, JobStatus.failed]))
    count = query.delete(synchronize_session=False)
    _audit(db, user.id, "clear_jobs", None, {"deleted": count, "scope": scope})
    db.commit()
    target_url = safe_referer_target(request, "/admin/jobs")
    return redirect_with_toast(target_url, f"Deleted {count} job(s).", "ok", "Jobs cleared")


# ── Admin Lead Search & Platform Lead Explorer ────────────────────────────

@router.get("/admin/lead-search")
def admin_lead_search(
    request: Request,
    user=Depends(require_admin),
    q: str | None = None,
    org_id: str | None = None,
    search_id: str | None = None,
    tier: str | None = None,
    status: str | None = None,
    sort: str = "score",
    page: int = 1,
    per_page: int = 10,
    db: Session = Depends(get_db),
):
    clean_q = (q or "").strip()
    org_id_int = int(org_id) if (org_id or "").strip().isdigit() else None
    search_id_int = int(search_id) if (search_id or "").strip().isdigit() else None

    all_orgs = db.query(Organization).order_by(Organization.name.asc()).all()
    orgs = {o.id: o.name for o in all_orgs}
    default_org = (
        db.query(Organization).filter(Organization.owner_id == user.id).first()
        or (all_orgs[0] if all_orgs else None)
    )

    lead_query = apply_lead_filters(
        db.query(Lead),
        q=clean_q,
        org_id=org_id_int,
        search_id=search_id_int,
        tier=tier,
        status=status,
        sort=sort,
    )
    paging = paginate(lead_query, page, per_page)
    leads = paging["rows"]

    active_search = db.get(Search, search_id_int) if search_id_int else None

    filters = {
        "q": clean_q,
        "org_id": str(org_id_int) if org_id_int else "",
        "search_id": str(search_id_int) if search_id_int else "",
        "tier": tier or "",
        "status": status or "",
        "sort": sort,
    }
    stats = {
        "total_leads": db.query(Lead).count(),
        "hot_leads": db.query(Lead).filter(Lead.tier == "hot").count(),
        "with_email": db.query(Lead).filter(Lead.email.isnot(None), Lead.email != "").count(),
        "searches_count": db.query(Search).count(),
    }

    return _render(
        request,
        "admin/lead_search.html",
        active_page="lead_search",
        page_title="Lead Search",
        page_sub="Run platform lead searches across active sources and explore all sourced prospects",
        leads=leads,
        orgs=orgs,
        all_orgs=all_orgs,
        default_org=default_org,
        active_search=active_search,
        source_summary=active_source_summary(db),
        stats=stats,
        q=clean_q,
        org_id_filter=org_id_int or "",
        search_id_filter=search_id_int or "",
        tier=tier or "",
        status=status or "",
        sort=sort,
        page=paging["page"],
        total_pages=paging["total_pages"],
        per_page=paging["per_page"],
        range_text=paging["range_text"] + " leads",
        base_url=build_page_url("/admin/lead-search", filters),
        filters=filters,
        settings=settings,
        user=user,
    )


@router.post("/admin/lead-search/run")
def admin_run_lead_search(
    request: Request,
    user=Depends(require_admin),
    org_id: int | None = Form(None),
    query: str = Form(""),
    role: str = Form(""),
    location: str = Form(""),
    industry: str = Form(""),
    company_size: str = Form(""),
    target_count: int = Form(10),
    admin_test: str = Form(""),
    db: Session = Depends(get_db),
):
    org = db.get(Organization, org_id) if org_id else None
    if not org:
        org = (
            db.query(Organization).filter(Organization.owner_id == user.id).first()
            or db.query(Organization).order_by(Organization.id.asc()).first()
        )
    if not org:
        return redirect_with_toast("/admin/lead-search", "Create an organization first.", "warn", "No workspace")

    final_query, structured = compose_search_query(
        query,
        role=role,
        location=location,
        industry=industry,
        company_size=company_size,
    )
    if not final_query:
        return redirect_with_toast(
            "/admin/lead-search",
            "Enter a search prompt or fill at least one guided filter.",
            "warn",
            "Search query required",
        )

    target_count = max(1, min(target_count, 500))
    bypass = admin_test == "on"
    if not bypass and not has_credits(org.id, target_count, db):
        return redirect_with_toast(
            "/admin/lead-search",
            f"{org.name} does not have {target_count} available credits. Enable 'Admin test run' or grant credits first.",
            "bad",
            "Insufficient workspace credits",
        )

    search = Search(
        org_id=org.id,
        user_id=user.id,
        query=final_query,
        plan_json=structured or None,
    )
    db.add(search)
    db.flush()
    job = Job(
        org_id=org.id,
        search_id=search.id,
        type="admin_test" if bypass else "search",
        status=JobStatus.queued,
        run_after=datetime.now(timezone.utc),
        result_summary={
            "target_count": target_count,
            "query": final_query,
            "admin_test": bypass,
        },
    )
    db.add(job)
    db.flush()
    _audit(
        db,
        user.id,
        "admin_lead_search",
        f"job:{job.id}",
        {"org_id": org.id, "target_count": target_count, "admin_test": bypass},
    )
    db.commit()
    return RedirectResponse(url=f"/admin/jobs/{job.id}", status_code=303)


@router.get("/admin/lead-search/export")
def admin_export_leads(
    request: Request,
    fmt: str = "csv",
    q: str | None = None,
    org_id: str | None = None,
    search_id: str | None = None,
    tier: str | None = None,
    status: str | None = None,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    org_id_int = int(org_id) if (org_id or "").strip().isdigit() else None
    search_id_int = int(search_id) if (search_id or "").strip().isdigit() else None
    leads = apply_lead_filters(
        db.query(Lead),
        q=q,
        org_id=org_id_int,
        search_id=search_id_int,
        tier=tier,
        status=status,
        sort="date",
    ).all()
    rows = lead_export_rows(leads, db=db)
    if fmt == "xlsx":
        chunks = iter_xlsx(rows)
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        name = "platform-leads.xlsx"
    else:
        chunks = iter_csv(rows)
        media = "text/csv"
        name = "platform-leads.csv"
    return StreamingResponse(
        chunks,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# ── Plans ─────────────────────────────────────────────────────────────────

@router.get("/admin/plans")
def admin_plans(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    # Show every canonical plan (active or hidden) so the super admin can
    # re-publish a hidden plan; `pro` stays excluded by CANONICAL_PLAN_CODES.
    plans = (
        db.query(Plan)
        .filter(Plan.code.in_(CANONICAL_PLAN_CODES))
        .order_by(Plan.sort_order.asc(), Plan.id.asc())
        .all()
    )
    credit_packs = (
        db.query(CreditPackage)
        .filter(~CreditPackage.code.in_(LEGACY_PACK_CODES))
        .order_by(CreditPackage.sort_order.asc(), CreditPackage.id.asc())
        .all()
    )
    return _render(
        request,
        "admin/plans.html",
        active_page="plans",
        page_title="Plans Editor",
        page_sub="Four published plans only: Starter, Growth, Scale, Enterprise",
        plans=plans,
        credit_packs=credit_packs,
        recommended_plan_code=RECOMMENDED_PLAN_CODE,
        contact_sales_plan_code=CONTACT_SALES_PLAN_CODE,
        settings=settings,
        user=user,
    )


@router.post("/admin/plans/{pid}/edit")
def admin_edit_plan(
    request: Request,
    pid: int,
    name: str = Form(...),
    price_inr: int = Form(...),
    monthly_credits: int = Form(...),
    seats: int = Form(...),
    price_usd_monthly: int = Form(0),
    price_usd_annual: int = Form(0),
    stripe_product_id: str = Form(""),
    stripe_price_monthly_id: str = Form(""),
    stripe_price_annual_id: str = Form(""),
    scoring: str = Form("basic"),
    saved_searches: str = Form(""),
    opener: str = Form(""),
    api_access: str = Form(""),
    is_active: str = Form(""),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    plan = db.get(Plan, pid)
    # Hidden (is_active=false) canonical plans stay editable so the super admin
    # can fix and re-publish them; only legacy `pro` is out of scope.
    if not plan or plan.code not in CANONICAL_PLAN_CODES:
        return redirect_with_toast(
            "/admin/plans", "That plan is not in the published catalog.", "warn", "Plan unavailable"
        )
    stripe_ids = {
        "stripe_product_id": stripe_product_id.strip(),
        "stripe_price_monthly_id": stripe_price_monthly_id.strip(),
        "stripe_price_annual_id": stripe_price_annual_id.strip(),
    }
    for field, value in stripe_ids.items():
        if value and not re.fullmatch(r"(?:prod|price)_[A-Za-z0-9_]{1,255}", value):
            return redirect_with_toast(
                "/admin/plans", f"Invalid Stripe ID in {field}.", "bad", "Plan not saved"
            )
    # Source/provider configuration is managed in the provider vault, never in plans.
    features = dict(plan.features or {})
    features["scoring"] = "full" if scoring == "full" else "basic"
    features["saved_searches"] = str(saved_searches).lower() in {"1", "on", "true", "yes"}
    features["opener"] = str(opener).lower() in {"1", "on", "true", "yes"}
    features["api_access"] = str(api_access).lower() in {"1", "on", "true", "yes"}
    plan.name = name.strip() or plan.name
    plan.price_inr = price_inr
    plan.price_usd_monthly = max(0, int(price_usd_monthly or 0))
    plan.price_usd_annual = max(0, int(price_usd_annual or 0))
    plan.stripe_product_id = stripe_ids["stripe_product_id"] or None
    plan.stripe_price_monthly_id = stripe_ids["stripe_price_monthly_id"] or None
    plan.stripe_price_annual_id = stripe_ids["stripe_price_annual_id"] or None
    plan.monthly_credits = monthly_credits
    plan.seats = seats
    plan.features = features
    plan.is_active = str(is_active).lower() in {"1", "on", "true", "yes"}
    _audit(db, user.id, "edit_plan", str(pid), {
        "name": plan.name,
        "price": price_inr,
        "credits": monthly_credits,
        "seats": seats,
        "scoring": features["scoring"],
        "saved_searches": features["saved_searches"],
        "opener": features["opener"],
        "api_access": features["api_access"],
        "is_active": plan.is_active,
    })
    db.commit()
    target_url = safe_referer_target(request, "/admin/plans")
    return redirect_with_toast(target_url, "", "ok", "Plan updated")


# ── Credit packs (top-ups shown on the workspace billing portal) ───────────

_PACK_CURRENCIES = {"USD", "INR"}
_STRIPE_PRICE_RE = re.compile(r"price_[A-Za-z0-9_]{1,255}")


def _pack_form_error(message: str) -> RedirectResponse:
    return redirect_with_toast("/admin/plans", message, "bad", "Credit pack not saved")


def _apply_pack_form(
    db: Session,
    pack: CreditPackage,
    *,
    name: str,
    description: str,
    credits: int,
    price_usd: int,
    price_inr: int,
    currency: str,
    sort_order: int,
    stripe_price_id: str,
    is_active: str,
) -> str | None:
    """Validate and apply submitted values. Returns an error message or None."""
    clean_name = (name or "").strip()
    if not clean_name:
        return "Credit pack name is required."
    try:
        credits_int = int(credits)
        usd_int = int(price_usd)
        inr_int = int(price_inr)
        sort_int = int(sort_order)
    except (TypeError, ValueError):
        return "Credits and prices must be whole numbers."
    if credits_int < 1:
        return "A credit pack must grant at least 1 credit."
    if usd_int < 0 or inr_int < 0:
        return "Prices cannot be negative."
    clean_currency = (currency or "").strip().upper()
    if clean_currency not in _PACK_CURRENCIES:
        return "Currency must be USD or INR."
    stripe_id = (stripe_price_id or "").strip()
    if stripe_id and not _STRIPE_PRICE_RE.fullmatch(stripe_id):
        return "Invalid Stripe price ID (expected price_...)."

    pack.name = clean_name
    pack.description = (description or "").strip()
    pack.credits = credits_int
    pack.price_usd = usd_int
    pack.price_inr = inr_int
    pack.currency = clean_currency
    pack.sort_order = sort_int
    pack.stripe_price_id = stripe_id or None
    pack.is_active = str(is_active).lower() in {"1", "on", "true", "yes"}
    return None


@router.post("/admin/plans/packs/{cid}/edit")
def admin_edit_credit_pack(
    request: Request,
    cid: int,
    name: str = Form(...),
    description: str = Form(""),
    credits: int = Form(...),
    price_usd: int = Form(0),
    price_inr: int = Form(0),
    currency: str = Form("USD"),
    sort_order: int = Form(0),
    stripe_price_id: str = Form(""),
    is_active: str = Form(""),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    pack = db.get(CreditPackage, cid)
    if not pack:
        return redirect_with_toast("/admin/plans", "Credit pack not found.", "warn", "Credit pack")
    if pack.code in LEGACY_PACK_CODES:
        return redirect_with_toast(
            "/admin/plans", "Legacy packs are out of the published catalog.", "warn", "Credit pack"
        )
    error = _apply_pack_form(
        db, pack, name=name, description=description, credits=credits,
        price_usd=price_usd, price_inr=price_inr, currency=currency,
        sort_order=sort_order, stripe_price_id=stripe_price_id, is_active=is_active,
    )
    if error:
        db.rollback()
        return _pack_form_error(error)
    _audit(db, user.id, "edit_credit_pack", pack.code, {
        "name": pack.name, "credits": pack.credits, "price_usd": pack.price_usd,
        "price_inr": pack.price_inr, "currency": pack.currency,
        "is_active": pack.is_active,
    })
    db.commit()
    target_url = safe_referer_target(request, "/admin/plans")
    return redirect_with_toast(target_url, "", "ok", "Credit pack updated")


# ── Provider vault ────────────────────────────────────────────────────────

def _flag(value: str | None) -> bool:
    return str(value or "").lower() in {"1", "on", "true", "yes"}


def _json_object(value: str | None) -> dict:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _merge_provider_config(row: ProviderConfig, submitted: dict) -> dict:
    """Keep real secret config values when a form echoes a masked placeholder."""
    existing = dict(row.config_json or {})
    merged: dict = {}
    for key, value in submitted.items():
        masked = isinstance(value, str) and ("•" in value or value == "Not configured")
        if key.lower() in _SECRET_CONFIG_KEYS and masked:
            if key in existing:
                merged[key] = existing[key]
            continue
        merged[key] = value
    for key, value in existing.items():
        if key.lower() in _SECRET_CONFIG_KEYS and key not in merged:
            merged[key] = value
    return merged


def _apply_provider_form(row: ProviderConfig, *, key: str, name: str, kind: str, category: str,
                         base_url: str, model: str, api_key: str, config_json: str,
                         enabled: str, is_public: str, is_default: str | None = None,
                         api_secret: str = "", webhook_secret: str = "") -> None:
    row.key = key.strip().lower()
    row.display_name = name.strip() or row.display_name
    row.kind = kind.strip() or "custom"
    row.category = category.strip() or "General"
    row.base_url = base_url.strip() or None
    row.model = model.strip() or None
    row.config_json = _merge_provider_config(row, _json_object(config_json))
    row.enabled = _flag(enabled)
    row.is_public = _flag(is_public)
    if is_default is not None:
        row.is_default = _flag(is_default)
    if api_key.strip():
        row.secret_ciphertext = encrypt_secret(api_key.strip())
    if api_secret.strip():
        row.secondary_secret_ciphertext = encrypt_secret(api_secret.strip())
    if webhook_secret.strip():
        row.webhook_secret_ciphertext = encrypt_secret(webhook_secret.strip())


def _apply_key_requirement(
    row: ProviderConfig, *, requires_api_key: str, is_public: str
) -> None:
    """Store an API key only for sources that actually require one."""
    config = dict(row.config_json or {})
    needs_key = _flag(requires_api_key) and not _flag(is_public)
    config["requires_api_key"] = needs_key
    row.config_json = config
    if not needs_key:
        row.secret_ciphertext = None


def _provider_page(row: ProviderConfig) -> str:
    """Where a provider is managed, so concerns never leak into each other."""
    if is_ai_provider(row):
        return "/admin/ai-providers"
    if is_payment_provider(row):
        return "/admin/payment-providers"
    if is_email_provider(row):
        return "/admin/notifications"
    return "/admin/providers"


def _guard_provider_page(row: ProviderConfig, target: str):
    """Return a redirect when a provider belongs to a different admin page."""
    page = _provider_page(row)
    if page != target:
        return redirect_with_toast(
            page, "Manage this provider on its dedicated settings page.", "info", "Wrong provider page"
        )
    return None


@router.get("/admin/providers")
def admin_providers(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    ensure_provider_defaults(db)
    db.commit()
    rows = [
        row for row in db.query(ProviderConfig).order_by(
            ProviderConfig.category, ProviderConfig.display_name
        ).all()
        if is_lead_provider(row)
    ]
    return _render(
        request,
        "admin/providers.html",
        active_page="providers",
        page_title="Provider Vault",
        page_sub="Data connections, enrichment, and public directories — AI, payments, and email have their own pages",
        providers=[provider_view(row) for row in rows],
        settings=settings,
        user=user,
    )


@router.post("/admin/providers/new")
def admin_new_provider(
    request: Request,
    key: str = Form(...),
    display_name: str = Form(...),
    kind: str = Form("custom"),
    category: str = Form("Custom"),
    base_url: str = Form(""),
    model: str = Form(""),
    api_key: str = Form(""),
    config_json: str = Form("{}"),
    enabled: str = Form("on"),
    is_public: str = Form(""),
    requires_api_key: str = Form("on"),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    if kind.strip().lower() in AI_PROVIDER_KINDS:
        return redirect_with_toast(
            "/admin/ai-providers", "AI providers are managed in the AI Engine.", "info", "Wrong provider page"
        )
    if kind.strip().lower() in PAYMENT_PROVIDER_KINDS:
        return redirect_with_toast(
            "/admin/payment-providers", "Gateways are configured in Gateway Setup.", "info", "Wrong provider page"
        )
    if kind.strip().lower() in {"email", "smtp"}:
        return redirect_with_toast(
            "/admin/notifications", "SMTP is configured under Notifications.", "info", "Wrong provider page"
        )
    clean_key = re.sub(r"[^a-z0-9_-]", "-", key.strip().lower())
    if not clean_key or db.query(ProviderConfig).filter(ProviderConfig.key == clean_key).first():
        return redirect_with_toast("/admin/providers", "Use a unique key.", "warn", "Provider not added")
    if base_url.strip():
        ok, url_msg = validate_external_url(base_url, allow_http=False)
        if not ok:
            return redirect_with_toast("/admin/providers", url_msg, "warn", "Invalid endpoint URL")
    row = ProviderConfig(key=clean_key, is_custom=True, secret_ciphertext=None, config_json={})
    _apply_provider_form(row, key=clean_key, name=display_name, kind=kind, category=category,
                         base_url=base_url, model=model, api_key=api_key,
                         config_json=config_json, enabled=enabled, is_public=is_public)
    _apply_key_requirement(
        row, requires_api_key=requires_api_key, is_public=is_public
    )
    db.add(row)
    _audit(db, user.id, "create_provider", clean_key, {"kind": row.kind, "custom": True})
    db.commit()
    return redirect_with_toast("/admin/providers", display_name, "ok", "Provider added")


@router.post("/admin/providers/{pid}/edit")
def admin_edit_provider(
    request: Request,
    pid: int,
    display_name: str = Form(...),
    kind: str = Form("custom"),
    category: str = Form("General"),
    base_url: str = Form(""),
    model: str = Form(""),
    api_key: str = Form(""),
    config_json: str = Form("{}"),
    enabled: str = Form("on"),
    is_public: str = Form(""),
    requires_api_key: str = Form("on"),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return not_found(request)
    guard = _guard_provider_page(row, "/admin/providers")
    if guard:
        return guard
    if base_url.strip():
        ok, url_msg = validate_external_url(base_url, allow_http=False)
        if not ok:
            return redirect_with_toast("/admin/providers", url_msg, "warn", "Invalid endpoint URL")
    _apply_provider_form(row, key=row.key, name=display_name, kind=kind, category=category,
                         base_url=base_url, model=model, api_key=api_key,
                         config_json=config_json, enabled=enabled, is_public=is_public)
    _apply_key_requirement(
        row, requires_api_key=requires_api_key, is_public=is_public
    )
    _audit(db, user.id, "edit_provider", row.key, {"kind": row.kind})
    db.commit()
    return redirect_with_toast("/admin/providers", display_name, "ok", "Provider saved")


@router.post("/admin/providers/{pid}/delete")
def admin_delete_provider(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return not_found(request)
    guard = _guard_provider_page(row, "/admin/providers")
    if guard:
        return guard
    if not row.is_custom:
        return redirect_with_toast("/admin/providers", "System providers cannot be deleted; disable it instead.", "warn", "Built-in provider")
    key = row.key
    db.delete(row)
    _audit(db, user.id, "delete_provider", key, {})
    db.commit()
    return redirect_with_toast("/admin/providers", key, "ok", "Provider deleted")


@router.post("/admin/providers/{pid}/test")
def admin_test_provider(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return not_found(request)
    guard = _guard_provider_page(row, "/admin/providers")
    if guard:
        return guard
    ok, message = test_provider(db, row)
    row.last_test_status = "ok" if ok else "failed"
    row.last_test_message = message
    row.last_tested_at = datetime.now(timezone.utc)
    _audit(db, user.id, "test_provider", row.key, {"result": "ok" if ok else "failed"})
    db.commit()
    return redirect_with_toast("/admin/providers", message, "ok" if ok else "warn", f"{row.display_name}: {'Connected' if ok else 'Failed'}")


@router.post("/admin/providers/{pid}/toggle")
def admin_toggle_provider(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return not_found(request)
    guard = _guard_provider_page(row, "/admin/providers")
    if guard:
        return guard
    row.enabled = not bool(row.enabled)
    state_label = "enabled" if row.enabled else "disabled"
    _audit(db, user.id, "toggle_provider", row.key, {"enabled": row.enabled})
    db.commit()
    return redirect_with_toast(
        "/admin/providers",
        f"{row.display_name} is now {state_label}.",
        "ok" if row.enabled else "info",
        f"Source {state_label}",
    )


@router.post("/admin/providers/{pid}/reveal")
def admin_reveal_provider(
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return JSONResponse(
            {"secret": "", **toast_payload("bad", "That provider was not found.", "Reveal failed")},
            status_code=404,
        )
    if _provider_page(row) != "/admin/providers":
        return JSONResponse(
            {"secret": "", **toast_payload("bad", "Use the dedicated provider settings page.", "Reveal failed")},
            status_code=400,
        )
    from app.services.crypto import decrypt_secret
    _audit(db, user.id, "reveal_provider", row.key, {})
    db.commit()
    return JSONResponse({"secret": decrypt_secret(row.secret_ciphertext) or ""})


@router.post("/admin/providers/{pid}/models")
def admin_provider_models(
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return JSONResponse(
            {"models": [], **toast_payload("bad", "That provider was not found.", "Model fetch failed")},
            status_code=404,
        )
    return JSONResponse({"models": fetch_models(db, row)})


# ── AI providers (separate from lead sources) ────────────────────────────

def _set_default_provider(db: Session, row: ProviderConfig, rows: list[ProviderConfig]) -> None:
    """Ensure exactly one provider per concern is marked as the default."""
    if not row.is_default:
        return
    for other in rows:
        if other.id != row.id and other.is_default:
            other.is_default = False


@router.get("/admin/ai-providers")
def admin_ai_providers(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    ensure_provider_defaults(db)
    db.commit()
    rows = [
        row for row in db.query(ProviderConfig).order_by(ProviderConfig.id).all()
        if is_ai_provider(row)
    ]
    views = [provider_view(row) for row in rows]
    default = resolve_default_llm(db)
    default_key = getattr(default, "key", None)

    # The UI manages exactly one provider. Other configured rows can exist via
    # API/legacy installs and still rotate behind the scenes, but they are not
    # offered as a second editable provider here. Selection is read-only: a GET
    # must not silently rewrite which vault row is the default.
    selected = next((view for view in views if view["is_default"]), None)
    if selected is None and default_key:
        selected = next((view for view in views if view["key"] == default_key), None)
    if selected is None and views:
        selected = views[0]
    if selected:
        default_key = selected["key"]

    return _render(
        request,
        "admin/ai_providers.html",
        active_page="ai_providers",
        page_title="AI Engine",
        page_sub="One editable provider powers both planning and scoring; extra configured models rotate automatically",
        providers=views,
        provider=selected,
        default_key=default_key,
        pool_size=len(views),
        settings=settings,
        user=user,
    )


@router.post("/admin/ai-providers/new")
def admin_new_ai_provider(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """The AI Engine manages one provider; extra providers come from the vault/API."""
    return redirect_with_toast(
        "/admin/ai-providers",
        "The AI Engine has one editable provider. Additional vault providers rotate automatically.",
        "info",
        "Single AI provider",
    )


@router.post("/admin/ai-providers/{pid}/edit")
def admin_edit_ai_provider(
    request: Request,
    pid: int,
    display_name: str = Form(...),
    base_url: str = Form(""),
    model: str = Form(""),
    api_key: str = Form(""),
    config_json: str = Form("{}"),
    enabled: str = Form("on"),
    is_default: str = Form(""),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return not_found(request)
    guard = _guard_provider_page(row, "/admin/ai-providers")
    if guard:
        return guard
    if base_url.strip():
        ok, url_msg = validate_provider_endpoint(base_url)
        if not ok:
            return redirect_with_toast("/admin/ai-providers", url_msg, "warn", "Invalid endpoint URL")
    _apply_provider_form(
        row, key=row.key, name=display_name, kind=row.kind if row.kind in AI_PROVIDER_KINDS else "llm",
        category="AI", base_url=base_url, model=model, api_key=api_key,
        config_json=config_json, enabled=enabled, is_public="", is_default=is_default,
    )
    db.flush()
    _set_default_provider(db, row, [r for r in db.query(ProviderConfig).all() if is_ai_provider(r)])
    _audit(db, user.id, "edit_ai_provider", row.key, {"default": row.is_default})
    db.commit()
    return redirect_with_toast("/admin/ai-providers", display_name, "ok", "AI provider saved")


@router.post("/admin/ai-providers/{pid}/delete")
def admin_delete_ai_provider(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Deleting a second AI provider from this UI is not part of the workflow."""
    return redirect_with_toast(
        "/admin/ai-providers",
        "The AI Engine keeps one managed provider. Disable vault providers instead of deleting them here.",
        "info",
        "Single AI provider",
    )


@router.post("/admin/ai-providers/{pid}/test")
def admin_test_ai_provider(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return not_found(request)
    guard = _guard_provider_page(row, "/admin/ai-providers")
    if guard:
        return guard
    ok, message = test_provider(db, row)
    row.last_test_status = "ok" if ok else "failed"
    row.last_test_message = message
    row.last_tested_at = datetime.now(timezone.utc)
    _audit(db, user.id, "test_ai_provider", row.key, {"result": "ok" if ok else "failed"})
    db.commit()
    return redirect_with_toast("/admin/ai-providers", message, "ok" if ok else "warn", f"{row.display_name}: {'Connected' if ok else 'Failed'}")


@router.post("/admin/ai-providers/{pid}/models")
def admin_ai_provider_models(
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row or not is_ai_provider(row):
        return JSONResponse(
            {"models": [], **toast_payload("bad", "That AI provider was not found.", "Model fetch failed")},
            status_code=404,
        )
    return JSONResponse({"models": fetch_models(db, row)})


@router.post("/admin/ai-providers/{pid}/reveal")
def admin_reveal_ai_provider(
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row or not is_ai_provider(row):
        return JSONResponse(
            {"secret": "", **toast_payload("bad", "That AI provider was not found.", "Reveal failed")},
            status_code=404,
        )
    from app.services.crypto import decrypt_secret

    _audit(db, user.id, "reveal_ai_provider", row.key, {})
    db.commit()
    return JSONResponse({"secret": decrypt_secret(row.secret_ciphertext) or ""})


# ── Payment providers ─────────────────────────────────────────────────────

@router.get("/admin/payment-providers")
def admin_payment_providers(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    ensure_provider_defaults(db)
    db.commit()
    rows = [row for row in db.query(ProviderConfig).all() if is_payment_provider(row)]
    rows.sort(key=lambda row: (row.key != "razorpay", row.key != "stripe", row.id or 0))
    config = payments_service.billing_config(db)
    if rows and not any(row.is_default for row in rows):
        for row in rows:
            row.is_default = row.key == config.provider
        db.commit()
    views = [provider_view(row) for row in rows]
    gateway_configs = {
        row.key: payments_service.billing_config(db, provider_key=row.key) for row in rows
    }
    origin = f"{request.url.scheme}://{request.url.netloc}"
    return _render(
        request,
        "admin/payment_providers.html",
        active_page="payment_providers",
        page_title="Gateway Setup",
        page_sub="Razorpay and Stripe can both be enabled, tested and used for live checkout",
        providers=views,
        gateway_configs=gateway_configs,
        webhook_urls={
            "razorpay": f"{origin}/billing/webhook",
            "stripe": f"{origin}/billing/webhook/stripe",
        },
        billing=config,
        settings=settings,
        user=user,
    )


@router.post("/admin/payment-providers/new")
def admin_new_payment_provider(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Gateway Setup is limited to the two supported payment providers."""
    return redirect_with_toast(
        "/admin/payment-providers",
        "Gateway Setup manages Razorpay and Stripe only.",
        "info",
        "Fixed gateways",
    )


@router.post("/admin/payment-providers/{pid}/edit")
def admin_edit_payment_provider(
    request: Request,
    pid: int,
    display_name: str = Form(...),
    base_url: str = Form(""),
    key_id: str = Form(""),
    key_secret: str = Form(""),
    webhook_secret: str = Form(""),
    config_json: str = Form("{}"),
    enabled: str = Form("on"),
    is_default: str = Form(""),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return not_found(request)
    guard = _guard_provider_page(row, "/admin/payment-providers")
    if guard:
        return guard
    if base_url.strip():
        ok, url_msg = validate_provider_endpoint(base_url)
        if not ok:
            return redirect_with_toast("/admin/payment-providers", url_msg, "warn", "Invalid endpoint URL")
    _apply_provider_form(
        row, key=row.key, name=display_name, kind="payment", category="Payments",
        base_url=base_url, model="", api_key=key_id, config_json=config_json,
        enabled=enabled, is_public="", is_default=is_default,
        api_secret=key_secret, webhook_secret=webhook_secret,
    )
    db.flush()
    _set_default_provider(db, row, [r for r in db.query(ProviderConfig).all() if is_payment_provider(r)])
    _audit(db, user.id, "edit_payment_provider", row.key, {"default": row.is_default})
    db.commit()
    return redirect_with_toast("/admin/payment-providers", display_name, "ok", "Payment provider saved")


@router.post("/admin/payment-providers/{pid}/test")
def admin_test_payment_provider(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return not_found(request)
    guard = _guard_provider_page(row, "/admin/payment-providers")
    if guard:
        return guard
    ok, message = test_provider(db, row)
    row.last_test_status = "ok" if ok else "failed"
    row.last_test_message = message
    row.last_tested_at = datetime.now(timezone.utc)
    _audit(db, user.id, "test_payment_provider", row.key, {"result": "ok" if ok else "failed"})
    db.commit()
    return redirect_with_toast("/admin/payment-providers", message, "ok" if ok else "warn", f"{row.display_name}: {'Connected' if ok else 'Failed'}")


@router.post("/admin/payment-providers/{pid}/reveal")
def admin_reveal_payment_secret(
    pid: int,
    field: str = Form("key_id"),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row or not is_payment_provider(row):
        return JSONResponse(
            {"secret": "", **toast_payload("bad", "That payment provider was not found.", "Reveal failed")},
            status_code=404,
        )
    from app.services.crypto import decrypt_secret

    column = {
        "key_id": row.secret_ciphertext,
        "key_secret": row.secondary_secret_ciphertext,
        "webhook_secret": row.webhook_secret_ciphertext,
    }.get(field, row.secret_ciphertext)
    _audit(db, user.id, "reveal_payment_secret", row.key, {"field": field})
    db.commit()
    return JSONResponse({"secret": decrypt_secret(column) or ""})


# ── Payments (plan transactions) ──────────────────────────────────────────

@router.get("/admin/payments")
def admin_payments(
    request: Request,
    user=Depends(require_admin),
    page: int = 1,
    per_page: int = 10,
    status: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
):
    status_filter = (status or "all").strip().lower()
    query = db.query(Payment).order_by(Payment.created_at.desc())
    if status_filter != "all":
        query = query.filter(Payment.status == status_filter)
    if q:
        like = f"%{q}%"
        org_ids = [row.id for row in db.query(Organization).filter(Organization.name.ilike(like)).all()]
        conditions = [Payment.provider_payment_id.ilike(like), Payment.provider_order_id.ilike(like)]
        if org_ids:
            conditions.append(Payment.org_id.in_(org_ids))
        query = query.filter(or_(*conditions))
    paging = paginate(query, page, per_page)
    metrics = payments_service.payment_metrics(db)
    webhook_events = db.query(WebhookEvent).order_by(WebhookEvent.created_at.desc()).limit(10).all()
    return _render(
        request,
        "admin/payments.html",
        active_page="payments",
        page_title="Payments",
        page_sub="Plan payment transactions, gateway statuses and webhook events — 10 per page",
        payments=paging["rows"],
        metrics=metrics,
        webhook_events=webhook_events,
        page=paging["page"],
        total_pages=paging["total_pages"],
        per_page=paging["per_page"],
        range_text=paging["range_text"],
        base_url=build_page_url("/admin/payments", {"q": q, "status": status_filter}),
        filters={"q": q or "", "status": status_filter},
        status_filter=status_filter,
        q=q or "",
        settings=settings,
        user=user,
    )


@router.get("/admin/payments/{pid}")
def admin_payment_detail(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    payment = db.get(Payment, pid)
    if not payment:
        return not_found(request)
    ledger = db.query(CreditLedger).filter(CreditLedger.payment_id == pid).order_by(
        CreditLedger.created_at.desc()
    ).all()
    events = (
        db.query(WebhookEvent).filter(WebhookEvent.event_id == payment.webhook_event_id).all()
        if payment.webhook_event_id else []
    )
    return _render(
        request,
        "admin/payment_detail.html",
        active_page="payments",
        page_title=f"Payment #{pid}",
        page_sub="Plan order, credit grants and webhook processing details",
        payment=payment,
        ledger=ledger,
        events=events,
        settings=settings,
        user=user,
    )


# ── Notifications ─────────────────────────────────────────────────────────

@router.get("/admin/notifications")
def admin_notifications(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    ensure_notification_defaults(db)
    db.commit()
    return _render(
        request,
        "admin/notifications.html",
        active_page="notifications",
        page_title="Notifications & Email",
        page_sub="SMTP delivery, event switches and editable theme-based email templates",
        events=get_events(db),
        templates=get_templates(db),
        smtp=smtp_config(db),
        settings=settings,
        user=user,
    )


@router.post("/admin/notifications/save")
async def admin_save_notifications(
    request: Request,
    smtp_host: str = Form(""),
    smtp_port: int = Form(587),
    smtp_user: str = Form(""),
    smtp_password: str = Form(""),
    smtp_from: str = Form(""),
    smtp_tls: str = Form(""),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    ensure_provider_defaults(db)
    form = await request.form()
    smtp = db.query(ProviderConfig).filter(ProviderConfig.key == "smtp").first()
    smtp.config_json = {
        "host": smtp_host.strip() or None,
        "port": smtp_port,
        "user": smtp_user.strip() or None,
        "from": smtp_from.strip() or settings.SMTP_FROM,
        "tls": _flag(smtp_tls),
    }
    if smtp_password.strip():
        smtp.secret_ciphertext = encrypt_secret(smtp_password.strip())
    smtp.enabled = bool(smtp_host.strip())

    for key in DEFAULT_EVENTS:
        row = db.get(NotificationSetting, key)
        if row:
            row.enabled = _flag(form.get(f"event_{key}"))
    for key in form.keys():
        if not key.startswith("template_"):
            continue
        template_key = key[len("template_"):]
        template = db.query(EmailTemplate).filter(EmailTemplate.key == template_key).first()
        if not template:
            continue
        subject = form.get(f"subject_{template_key}")
        text_body = form.get(f"text_{template_key}")
        html_body = form.get(f"html_{template_key}")
        theme = form.get(f"theme_{template_key}")
        if subject is not None:
            template.subject = subject
        if text_body is not None:
            template.text_body = text_body
        if html_body is not None:
            template.html_body = html_body
        if theme in {"light", "dark"}:
            template.theme = theme

    _audit(db, user.id, "update_notifications", None, {"smtp_host": smtp_host})
    db.commit()
    return redirect_with_toast("/admin/notifications", "SMTP and templates updated.", "ok", "Notifications saved")


@router.post("/admin/notifications/smtp/test")
def admin_test_smtp(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    ensure_provider_defaults(db)
    smtp = db.query(ProviderConfig).filter(ProviderConfig.key == "smtp").first()
    ok, message = test_provider(db, smtp)
    smtp.last_test_status = "ok" if ok else "failed"
    smtp.last_test_message = message
    smtp.last_tested_at = datetime.now(timezone.utc)
    _audit(db, user.id, "test_smtp", None, {"result": "ok" if ok else "failed"})
    db.commit()
    return redirect_with_toast("/admin/notifications", message, "ok" if ok else "warn", "SMTP test")


@router.post("/admin/notifications/smtp/reveal")
def admin_reveal_smtp(
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    from app.services.crypto import decrypt_secret

    ensure_provider_defaults(db)
    smtp = db.query(ProviderConfig).filter(ProviderConfig.key == "smtp").first()
    _audit(db, user.id, "reveal_smtp", "smtp", {})
    db.commit()
    return JSONResponse({"secret": (decrypt_secret(smtp.secret_ciphertext) if smtp else "") or ""})


@router.post("/admin/notifications/preview/{key}")
def admin_preview_template(
    key: str,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    template = db.query(EmailTemplate).filter(EmailTemplate.key == key).first()
    if not template:
        return JSONResponse(
            {"ok": False, **toast_payload("bad", "Template not found.", "Preview failed")},
            status_code=404,
        )
    _, _, html = render_template(template, variables_for(key, {}))
    return HTMLResponse(html or "<p>No HTML body configured.</p>")


# ── Audit log ─────────────────────────────────────────────────────────────

def _audit_query(db: Session, action_filter: str | None, q: str | None):
    query = db.query(AuditLog)
    if action_filter:
        query = query.filter(AuditLog.action == action_filter)
    if q:
        like = f"%{q}%"
        query = query.filter((AuditLog.action.ilike(like)) | (AuditLog.target.ilike(like)))
    return query.order_by(AuditLog.created_at.desc())


@router.get("/admin/audit")
def admin_audit(
    request: Request,
    user=Depends(require_admin),
    page: int = 1,
    per_page: int = 10,
    action: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
):
    action_filter = (action or "").strip()
    paging = paginate(_audit_query(db, action_filter, q), page, per_page)
    actions = [
        row[0] for row in db.query(AuditLog.action).distinct().order_by(AuditLog.action).all()
    ]
    return _render(
        request,
        "admin/audit.html",
        active_page="audit",
        page_title="Audit Log",
        page_sub="Chronological record of administrative operations and security events",
        logs=paging["rows"],
        page=paging["page"],
        total_pages=paging["total_pages"],
        per_page=paging["per_page"],
        range_text=paging["range_text"],
        base_url=build_page_url("/admin/audit", {"q": q, "action": action_filter}),
        filters={"q": q or "", "action": action_filter},
        q=q or "",
        action_filter=action_filter,
        actions=actions,
        settings=settings,
        user=user,
    )


@router.post("/admin/audit/clear")
def admin_clear_audit(
    request: Request,
    scope: str = Form("all"),
    page: int = Form(1),
    per_page: int = Form(10),
    action: str = Form(""),
    q: str = Form(""),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    action_filter = (action or "").strip()
    if scope == "page":
        query = _audit_query(db, action_filter, q)
        safe_page, safe_per_page, offset, _ = normalize_page(page, per_page, query.count())
        rows = query.offset(offset).limit(safe_per_page).all()
        ids = [row.id for row in rows]
        deleted = (
            db.query(AuditLog).filter(AuditLog.id.in_(ids)).delete(synchronize_session=False)
            if ids else 0
        )
    else:
        deleted = db.query(AuditLog).delete(synchronize_session=False)

    _audit(
        db,
        user.id,
        "clear_audit",
        None,
        {"deleted": deleted, "scope": scope, "page": page if scope == "page" else None},
    )
    db.commit()
    target = build_page_url("/admin/audit", {"q": q, "action": action_filter})
    return redirect_with_toast(target, f"Cleared {deleted} audit entries.", "ok", "Audit log cleared")


# ── Site CMS ──────────────────────────────────────────────────────────────

@router.get("/admin/cms")
def admin_cms(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    content = get_cms(db)
    groups = _cms_groups(content)
    return _render(
        request,
        "admin/cms.html",
        active_page="cms",
        page_title="Site CMS",
        page_sub="Edit landing-page copy, SEO tags, FAQs and AI answers without touching code",
        groups=groups,
        total_fields=sum(len(group["fields"]) for group in groups),
        content=content,
        settings=settings,
        user=user,
    )


@router.post("/admin/cms/{group}/save")
async def admin_save_cms(
    request: Request,
    group: str,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    kinds = {
        spec["key"]: spec["kind"]
        for spec in field_specs(get_cms(db))
        if "." in spec["key"] and spec["key"].split(".", 1)[0] == group
    }
    if not kinds:
        return not_found(request, "That CMS section was not found.")

    form = await request.form()
    updates: dict = {}
    changed: list[str] = []
    for key, raw in form.items():
        if key not in kinds:
            continue
        try:
            value = parse_field(kinds[key], str(raw))
        except (ValueError, TypeError) as exc:
            return redirect_with_toast("/admin/cms", f"{key}: {exc}", "bad", "CMS value not saved")
        nested_update(updates, key.split(".", 1)[1], value)
        changed.append(key)

    save_group(db, group, updates)
    _audit(db, user.id, "cms_update", group, {"fields": changed})
    db.commit()
    return redirect_with_toast("/admin/cms", f"Updated {len(changed)} field(s) in {group}.", "ok", "CMS section saved")


# ── Blog & Articles ───────────────────────────────────────────────────────

@router.get("/admin/blog")
def admin_blog_list(
    request: Request,
    user=Depends(require_admin),
    page: int = 1,
    per_page: int = 10,
    status: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
):
    status_filter = (status or "all").strip().lower()
    if status_filter not in {"all", "published", "draft"}:
        status_filter = "all"
    query = db.query(BlogPost).order_by(BlogPost.created_at.desc())
    if status_filter == "published":
        query = query.filter(BlogPost.is_published.is_(True))
    elif status_filter == "draft":
        query = query.filter(BlogPost.is_published.is_(False))
    if q:
        like = f"%{q}%"
        query = query.filter(
            (BlogPost.title.ilike(like)) | (BlogPost.excerpt.ilike(like)) | (BlogPost.body.ilike(like))
        )
    paging = paginate(query, page, per_page)
    count = paging["total"]
    return _render(
        request,
        "admin/blog_list.html",
        active_page="blog",
        page_title="Blog & Articles",
        page_sub=f"{count} article{'s' if count != 1 else ''} — manage drafts, publishing and metadata",
        posts=paging["rows"],
        total_posts=count,
        page=paging["page"],
        total_pages=paging["total_pages"],
        per_page=paging["per_page"],
        range_text=paging["range_text"],
        base_url=build_page_url("/admin/blog", {"q": q, "status": status_filter}),
        filters={"q": q or "", "status": status_filter},
        status_filter=status_filter,
        q=q or "",
        settings=settings,
        user=user,
    )


@router.post("/admin/blog/preview")
async def admin_blog_preview(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    from app.main import templates

    form = await request.form()
    body = str(form.get("body") or "")
    context = {
        "request": request,
        "user": user,
        "title": str(form.get("title") or ""),
        "excerpt": str(form.get("excerpt") or ""),
        "cover_url": str(form.get("cover_url") or ""),
        "author": str(form.get("author") or ""),
        "body_html": render_markdown(body),
    }
    return HTMLResponse(templates.get_template("admin/blog_preview.html").render(**context))


@router.get("/admin/blog/new")
def admin_blog_new(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    return _render(
        request,
        "admin/blog_edit.html",
        active_page="blog",
        page_title="New article",
        page_sub="Write and publish an article for the public blog",
        post=None,
        post_body="",
        settings=settings,
        user=user,
    )


@router.get("/admin/blog/{pid}/edit")
def admin_blog_edit(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    post = db.get(BlogPost, pid)
    if not post:
        return not_found(request)
    return _render(
        request,
        "admin/blog_edit.html",
        active_page="blog",
        page_title="Edit article",
        page_sub=f"Editing “{post.title}”",
        post=post,
        post_body=post.body or "",
        settings=settings,
        user=user,
    )


@router.post("/admin/blog/new")
async def admin_blog_create(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    data = _blog_form_data(await request.form())
    if not data["title"]:
        return redirect_with_toast("/admin/blog/new", "A title is required.", "bad", "Article not created")

    base_slug = _slugify(data["slug"] or data["title"])
    slug = _unique_slug(db, base_slug)
    now = datetime.now(timezone.utc)
    post = BlogPost(
        title=data["title"],
        slug=slug,
        excerpt=data["excerpt"],
        body=data["body"],
        cover_url=data["cover_url"],
        author=data["author"],
        tags=data["tags"],
        meta_title=data["meta_title"],
        meta_description=data["meta_description"],
        is_published=data["is_published"],
        published_at=now if data["is_published"] else None,
        created_at=now,
    )
    db.add(post)
    db.flush()
    _audit(db, user.id, "blog_create", str(post.id), {"slug": slug, "is_published": post.is_published})
    db.commit()
    return redirect_with_toast("/admin/blog", f"“{post.title}” was saved as a draft." if not post.is_published else f"“{post.title}” is live.", "ok", "Article created")


@router.post("/admin/blog/{pid}/update")
async def admin_blog_update(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    post = db.get(BlogPost, pid)
    if not post:
        return not_found(request)

    data = _blog_form_data(await request.form())
    if not data["title"]:
        return redirect_with_toast(f"/admin/blog/{pid}/edit", "A title is required.", "bad", "Article not saved")

    base_slug = _slugify(data["slug"] or data["title"])
    post.slug = _unique_slug(db, base_slug, exclude_id=pid)
    post.title = data["title"]
    post.excerpt = data["excerpt"]
    post.body = data["body"]
    post.cover_url = data["cover_url"]
    post.author = data["author"]
    post.tags = data["tags"]
    post.meta_title = data["meta_title"]
    post.meta_description = data["meta_description"]

    was_published = bool(post.is_published)
    post.is_published = data["is_published"]
    if post.is_published and not was_published:
        post.published_at = datetime.now(timezone.utc)
    elif not post.is_published:
        post.published_at = None
    elif post.published_at is None:
        post.published_at = datetime.now(timezone.utc)

    _audit(db, user.id, "blog_update", str(pid), {"slug": post.slug, "is_published": post.is_published})
    db.commit()
    return redirect_with_toast("/admin/blog", f"“{post.title}” was saved.", "ok", "Article updated")


@router.post("/admin/blog/{pid}/publish")
def admin_blog_toggle_publish(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    post = db.get(BlogPost, pid)
    if not post:
        return not_found(request)

    post.is_published = not post.is_published
    if post.is_published:
        post.published_at = datetime.now(timezone.utc)
    else:
        post.published_at = None
    _audit(db, user.id, "blog_publish", str(pid), {"is_published": post.is_published})
    db.commit()
    return redirect_with_toast("/admin/blog", f"“{post.title}” updated.", "ok", "Article published" if post.is_published else "Article unpublished")


@router.post("/admin/blog/{pid}/delete")
def admin_blog_delete(
    request: Request,
    pid: int,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    post = db.get(BlogPost, pid)
    if not post:
        return not_found(request)

    title = post.title
    db.delete(post)
    _audit(db, user.id, "blog_delete", str(pid), {"title": title})
    db.commit()
    return redirect_with_toast("/admin/blog", f"“{title}” was removed.", "ok", "Article deleted")
