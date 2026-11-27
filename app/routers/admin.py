from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.auth.deps import require_admin
from app.config import settings
from app.db import get_db
from app.models import (
    AuditLog, BlogPost, EmailTemplate, Job, JobStatus, Membership, Organization,
    NotificationSetting, Plan, ProviderConfig, SiteSetting, Subscription, SubStatus, User,
)
from app.services.cms import field_specs, get_cms, nested_update, parse_field, save_group
from app.services.crypto import encrypt_secret
from app.services.notifications import (
    DEFAULT_EVENTS, ensure_notification_defaults, get_events, get_templates,
    render_template, smtp_config, variables_for,
)
from app.services.provider_tests import fetch_models, test_provider
from app.services.provider_vault import ensure_provider_defaults, provider_view
from app.services.quota import add_credits, get_credits
from app.responses import not_found, redirect_with_toast, toast_payload

router = APIRouter()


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

    # MRR Line chart data
    mrr_line = {
        "points": [
            {"x": 60, "y": 180, "w": "May", "t": f"₹{mrr // 4}"},
            {"x": 160, "y": 150, "w": "Jun", "t": f"₹{mrr // 3}"},
            {"x": 260, "y": 120, "w": "Jul", "t": f"₹{mrr // 2}"},
            {"x": 360, "y": 90, "w": "Aug", "t": f"₹{int(mrr * 0.75)}"},
            {"x": 460, "y": 60, "w": "Sep", "t": f"₹{mrr}"},
            {"x": 520, "y": 50, "w": "Oct", "t": f"₹{mrr}"},
        ],
        "line_d": "M 60,180 L 160,150 L 260,120 L 360,90 L 460,60 L 520,50",
        "area_d": "M 40,210 L 60,180 L 160,150 L 260,120 L 360,90 L 460,60 L 520,50 L 520,210 Z",
        "grid": [
            {"y": 50, "ty": 54, "l": f"₹{mrr or 1000}"},
            {"y": 120, "ty": 124, "l": f"₹{(mrr or 1000) // 2}"},
            {"y": 190, "ty": 194, "l": "₹0"}
        ]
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

    PAGE_SIZE = 6
    total_users = query.count()
    total_pages = max(1, (total_users + PAGE_SIZE - 1) // PAGE_SIZE) if total_users > 0 else 1
    page = max(1, min(page, total_pages))
    users = query.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE).all()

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

    start_idx = (page - 1) * PAGE_SIZE + 1 if total_users > 0 else 0
    end_idx = min(page * PAGE_SIZE, total_users)
    range_text = f"Showing {start_idx}-{end_idx} of {total_users} users"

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
        page_size=PAGE_SIZE,
        range_text=range_text,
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
    target_url = request.headers.get("referer") or "/admin/users"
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
    target_url = request.headers.get("referer") or "/admin/users"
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
    target_url = request.headers.get("referer") or "/admin/users"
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
    target_url = request.headers.get("referer") or "/admin/users"
    return redirect_with_toast(target_url, "", "ok", "Plan changed")


# ── Jobs ──────────────────────────────────────────────────────────────────

@router.get("/admin/jobs")
def admin_jobs(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    jobs = db.query(Job).order_by(Job.created_at.desc()).limit(100).all()
    orgs = {o.id: o.name for o in db.query(Organization).all()}
    return _render(
        request,
        "admin/jobs.html",
        active_page="jobs",
        page_title="Jobs Monitor",
        page_sub=f"Monitoring background sourcing and enrichment jobs across {len(orgs)} organizations",
        jobs=jobs,
        orgs=orgs,
        settings=settings,
        user=user,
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
    target_url = request.headers.get("referer") or "/admin/jobs"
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
    target_url = request.headers.get("referer") or "/admin/jobs"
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
    target_url = request.headers.get("referer") or "/admin/jobs"
    return redirect_with_toast(target_url, f"Deleted {count} job(s).", "ok", "Jobs cleared")


# ── Plans ─────────────────────────────────────────────────────────────────

@router.get("/admin/plans")
def admin_plans(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    plans = db.query(Plan).order_by(Plan.price_inr).all()
    return _render(
        request,
        "admin/plans.html",
        active_page="plans",
        page_title="Plans Editor",
        page_sub="Configure subscription pricing, monthly quotas, and team seats",
        plans=plans,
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
    scoring: str = Form("basic"),
    saved_searches: str = Form(""),
    opener: str = Form(""),
    api_access: str = Form(""),
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    plan = db.get(Plan, pid)
    if not plan:
        return not_found(request)
    # Source/provider configuration is managed in the provider vault, never in plans.
    features = dict(plan.features or {})
    features["scoring"] = "full" if scoring == "full" else "basic"
    features["saved_searches"] = str(saved_searches).lower() in {"1", "on", "true", "yes"}
    features["opener"] = str(opener).lower() in {"1", "on", "true", "yes"}
    features["api_access"] = str(api_access).lower() in {"1", "on", "true", "yes"}
    plan.name = name.strip() or plan.name
    plan.price_inr = price_inr
    plan.monthly_credits = monthly_credits
    plan.seats = seats
    plan.features = features
    _audit(db, user.id, "edit_plan", str(pid), {
        "name": plan.name,
        "price": price_inr,
        "credits": monthly_credits,
        "seats": seats,
        "scoring": features["scoring"],
        "saved_searches": features["saved_searches"],
        "opener": features["opener"],
        "api_access": features["api_access"],
    })
    db.commit()
    target_url = request.headers.get("referer") or "/admin/plans"
    return redirect_with_toast(target_url, "", "ok", "Plan updated")


# ── Provider vault ────────────────────────────────────────────────────────

def _flag(value: str | None) -> bool:
    return str(value or "").lower() in {"1", "on", "true", "yes"}


def _json_object(value: str | None) -> dict:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _apply_provider_form(row: ProviderConfig, *, key: str, name: str, kind: str, category: str,
                         base_url: str, model: str, api_key: str, config_json: str,
                         enabled: str, is_public: str) -> None:
    row.key = key.strip().lower()
    row.display_name = name.strip() or row.display_name
    row.kind = kind.strip() or "custom"
    row.category = category.strip() or "General"
    row.base_url = base_url.strip() or None
    row.model = model.strip() or None
    row.config_json = _json_object(config_json)
    row.enabled = _flag(enabled)
    row.is_public = _flag(is_public)
    if api_key.strip():
        row.secret_ciphertext = encrypt_secret(api_key.strip())


@router.get("/admin/providers")
def admin_providers(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    ensure_provider_defaults(db)
    db.commit()
    rows = db.query(ProviderConfig).order_by(ProviderConfig.category, ProviderConfig.display_name).all()
    return _render(
        request,
        "admin/providers.html",
        active_page="providers",
        page_title="Provider Vault",
        page_sub="Encrypted credentials, safe connection tests and public directory providers",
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
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    clean_key = re.sub(r"[^a-z0-9_-]", "-", key.strip().lower())
    if not clean_key or db.query(ProviderConfig).filter(ProviderConfig.key == clean_key).first():
        return redirect_with_toast("/admin/providers", "Use a unique key.", "warn", "Provider not added")
    row = ProviderConfig(key=clean_key, is_custom=True, secret_ciphertext=None, config_json={})
    _apply_provider_form(row, key=clean_key, name=display_name, kind=kind, category=category,
                         base_url=base_url, model=model, api_key=api_key,
                         config_json=config_json, enabled=enabled, is_public=is_public)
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
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.get(ProviderConfig, pid)
    if not row:
        return not_found(request)
    _apply_provider_form(row, key=row.key, name=display_name, kind=kind, category=category,
                         base_url=base_url, model=model, api_key=api_key,
                         config_json=config_json, enabled=enabled, is_public=is_public)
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
    ok, message = test_provider(db, row)
    row.last_test_status = "ok" if ok else "failed"
    row.last_test_message = message
    row.last_tested_at = datetime.now(timezone.utc)
    _audit(db, user.id, "test_provider", row.key, {"result": "ok" if ok else "failed"})
    db.commit()
    return redirect_with_toast("/admin/providers", message, "ok" if ok else "warn", f"{row.display_name}: {'Connected' if ok else 'Failed'}")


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

@router.get("/admin/audit")
def admin_audit(
    request: Request,
    user=Depends(require_admin),
    db: Session = Depends(get_db),
):
    logs = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(100).all()
    return _render(
        request,
        "admin/audit.html",
        active_page="audit",
        page_title="Audit Log",
        page_sub="Chronological record of administrative operations and security events",
        logs=logs,
        settings=settings,
        user=user,
    )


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
    db: Session = Depends(get_db),
):
    posts = db.query(BlogPost).order_by(BlogPost.created_at.desc()).all()
    count = len(posts)
    return _render(
        request,
        "admin/blog_list.html",
        active_page="blog",
        page_title="Blog & Articles",
        page_sub=f"{count} article{'s' if count != 1 else ''} — manage drafts, publishing and metadata",
        posts=posts,
        settings=settings,
        user=user,
    )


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
