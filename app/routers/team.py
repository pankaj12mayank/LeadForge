from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.auth.deps import can_manage_billing, current_membership, current_org_id, require_tenant_owner, require_user
from app.auth.security import hash_password
from app.config import settings
from app.db import get_db
from app.models import Membership, OrgRole, Organization, Plan, Role, Subscription, User
from app.pagination import paginate, page_url as build_page_url
from app.responses import not_found, redirect_with_toast
from app.services.quota import get_credits

router = APIRouter()


def _render(request: Request, template: str, status_code: int = 200, user=None, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    ctx.setdefault("user", user)
    return HTMLResponse(templates.get_template(template).render(**ctx), status_code=status_code)


def _org_plan(db: Session, org_id: int) -> tuple[int, int]:
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    plan = db.get(Plan, sub.plan_id) if sub and sub.plan_id else None
    seats = plan.seats if plan else 1
    used = db.query(Membership).filter(Membership.org_id == org_id).count()
    return int(seats or 1), int(used)


@router.get("/team")
def team_page(
    request: Request,
    user=Depends(require_user),
    membership: Membership = Depends(current_membership),
    org_id: int = Depends(current_org_id),
    page: int = 1,
    per_page: int = 10,
    db: Session = Depends(get_db),
):
    seats, used = _org_plan(db, org_id)
    query = (
        db.query(User, Membership)
        .join(Membership, Membership.user_id == User.id)
        .filter(Membership.org_id == org_id)
        .order_by(Membership.id)
    )
    paged = paginate(query, page, per_page)
    members = paged["rows"]
    rows = [{
        "membership_id": m.id,
        "user_id": u.id,
        "name": u.name or u.email,
        "email": u.email,
        "role": getattr(m.role, "value", m.role),
        "is_active": u.is_active,
        "joined": m.created_at.strftime("%b %d, %Y") if m.created_at else "",
    } for u, m in members]
    sub = (
        db.query(Subscription)
        .filter(Subscription.org_id == org_id)
        .order_by(Subscription.created_at.desc())
        .first()
    )
    plan = db.get(Plan, sub.plan_id) if sub and sub.plan_id else None
    credits = get_credits(org_id, db)
    org = db.get(Organization, org_id)
    owner_user = db.get(User, org.owner_id) if org else None
    return _render(
        request,
        "team.html",
        active_page="team",
        page_title="Team",
        page_sub="Workspace owner and team members" if not can_manage_billing(user, membership) else "Workspace members and included seats",
        members=rows,
        page=paged["page"],
        total_pages=paged["total_pages"],
        per_page=paged["per_page"],
        range_text=paged["range_text"] + " members",
        base_url=build_page_url("/team"),
        filters={},
        seats=seats,
        used=used,
        remaining=max(0, seats - used),
        can_manage=can_manage_billing(user, membership),
        is_owner=getattr(membership.role, "value", membership.role) == OrgRole.owner.value,
        credits=credits,
        plan=plan,
        sub=sub,
        org=org,
        owner_user=owner_user,
        membership=membership,
        settings=settings,
        user=user,
    )


@router.post("/team/add")
def add_team_member(
    request: Request,
    email: str = Form(...),
    name: str = Form(""),
    password: str = Form(...),
    user=Depends(require_tenant_owner),
    membership: Membership = Depends(current_membership),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    seats, used = _org_plan(db, org_id)
    if used >= seats:
        return redirect_with_toast("/team", f"This plan includes {seats} seat(s).", "warn", "Seat limit reached")

    clean_email = email.strip().lower()
    if not clean_email or "@" not in clean_email:
        return redirect_with_toast("/team", "Enter a valid work email.", "warn", "Invalid email")

    target = db.query(User).filter(User.email == clean_email).first()
    if not target:
        target = User(
            email=clean_email,
            name=name.strip() or clean_email.split("@")[0],
            password_hash=hash_password(password),
            role=Role.team_member,
            is_active=True,
        )
        db.add(target)
        db.flush()
    elif not target.is_active:
        return redirect_with_toast(
            "/team", "That account is disabled. Ask an administrator to reactivate it.", "warn", "Account disabled"
        )

    existing = db.query(Membership).filter(
        Membership.org_id == org_id,
        Membership.user_id == target.id,
    ).first()
    if existing:
        return redirect_with_toast("/team", "That user is already in this workspace.", "warn", "Already a member")

    db.add(Membership(org_id=org_id, user_id=target.id, role=OrgRole.member))
    db.commit()
    try:
        from app.services.notifications import send_notification

        org_row = db.get(Organization, org_id)
        send_notification(
            "team_invite",
            clean_email,
            {
                "owner_name": user.name or user.email,
                "workspace_name": org_row.name if org_row else "LeadForge workspace",
                "member_email": clean_email,
            },
            db,
        )
    except Exception:
        pass
    return redirect_with_toast("/team", f"{clean_email} can sign in on this URL.", "ok", "Team member added")


@router.post("/team/{member_id}/remove")
def remove_team_member(
    request: Request,
    member_id: int,
    user=Depends(require_tenant_owner),
    org_id: int = Depends(current_org_id),
    db: Session = Depends(get_db),
):
    membership = db.get(Membership, member_id)
    if not membership or membership.org_id != org_id:
        return not_found(request)
    if getattr(membership.role, "value", membership.role) == OrgRole.owner.value:
        return redirect_with_toast("/team", "The workspace owner must remain.", "warn", "Owner cannot be removed")
    if membership.user_id == user.id:
        return redirect_with_toast("/team", "Use another owner account.", "warn", "Cannot remove yourself")

    db.delete(membership)
    # Membership revocation is workspace-scoped. Never disable a global account
    # because one tenant removed it.
    db.commit()
    return redirect_with_toast("/team", "Their workspace access has been revoked.", "ok", "Member removed")
