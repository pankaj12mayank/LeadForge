from __future__ import annotations

from urllib.parse import urlencode

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db import SessionLocal, get_db
from app.models import Membership, OrgRole, User


def _role(user: User | None) -> str:
    if not user:
        return ""
    value = getattr(user.role, "value", user.role)
    return str(value or "")


def is_system_owner(user: User | None) -> bool:
    return _role(user) in {"system_owner", "admin"}


def is_tenant_owner(user: User | None) -> bool:
    return _role(user) in {"tenant_owner", "user"}


def _get_current_user(request: Request, db: Session) -> User | None:
    """Resolve the logged-in user from the session cookie using an existing db session."""
    token = request.cookies.get("session")
    if not token:
        return None
    from app.auth.security import read_session_payload, read_session_token

    uid = read_session_token(token)
    if not uid:
        return None
    payload = read_session_payload(token)
    version = int(payload.get("sv", 0) or 0)
    user = db.get(User, uid)
    if not user or not user.is_active:
        return None
    if int(user.session_version or 0) != version:
        return None
    return user


def current_user(request: Request) -> User | None:
    """Plain helper used by template _render functions. Creates its own session."""
    db = SessionLocal()
    try:
        return _get_current_user(request, db)
    finally:
        db.close()


def get_current_user_dep(
    request: Request, db: Session = Depends(get_db)
) -> User | None:
    """FastAPI dependency version of current_user."""
    return _get_current_user(request, db)


def require_user(user: User | None = Depends(get_current_user_dep)) -> User:
    if not user:
        raise HTTPException(status_code=303, headers={"Location": "/auth/login"})
    return user


def current_membership(
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> Membership:
    """Return the membership for the org in the session, with a safe fallback."""
    from app.auth.security import read_session_payload

    payload = read_session_payload(request.cookies.get("session", ""))
    org_id = payload.get("org_id")
    membership = None
    if org_id:
        membership = db.query(Membership).filter(
            Membership.user_id == user.id,
            Membership.org_id == int(org_id),
        ).first()
    if not membership:
        membership = db.query(Membership).filter(Membership.user_id == user.id).first()
    if not membership:
        if is_system_owner(user):
            query = urlencode({
                "toast_kind": "info",
                "toast_title": "System owner",
                "toast_msg": "System owners use the admin panel; no customer workspace is attached.",
            })
            raise HTTPException(status_code=303, headers={"Location": "/admin?" + query})
        raise HTTPException(status_code=400, detail="No organization")
    return membership


def current_org_id(membership: Membership = Depends(current_membership)) -> int:
    return membership.org_id


def membership_is_owner(membership: Membership) -> bool:
    value = getattr(membership.role, "value", membership.role)
    return str(value) in {OrgRole.owner.value, "owner"}


def require_system_owner(user: User = Depends(require_user)) -> User:
    if not is_system_owner(user):
        raise HTTPException(status_code=403, detail="System owner only")
    return user


# Backwards-compatible alias used by existing admin routes.
require_admin = require_system_owner


def require_tenant_owner(
    user: User = Depends(require_user),
    membership: Membership = Depends(current_membership),
) -> User:
    if not (is_tenant_owner(user) and membership_is_owner(membership)):
        raise HTTPException(status_code=403, detail="Tenant owner only")
    return user


def require_tenant_member(
    user: User = Depends(require_user),
    membership: Membership = Depends(current_membership),
) -> User:
    return user


def can_manage_billing(
    user: User,
    membership: Membership,
) -> bool:
    return is_tenant_owner(user) and membership_is_owner(membership)


def user_role_label(user: User | None) -> str:
    value = _role(user)
    if value == "system_owner" or value == "admin":
        return "System owner"
    if value == "tenant_owner":
        return "Tenant owner"
    if value == "team_member":
        return "Team member"
    return value.title() or "User"
