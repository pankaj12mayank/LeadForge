from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.auth.deps import current_user, is_system_owner
from app.config import settings
from app.db import get_db
from app.models import BlogPost, Plan
from app.services import signals
from app.services.cms import get_cms

router = APIRouter()


def _render(request: Request, template: str, status_code: int = 200, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    user = current_user(request)
    ctx.setdefault("user", user)
    ctx.setdefault("user_is_system_owner", is_system_owner(user))
    ctx.setdefault("workspace_url", "/admin" if is_system_owner(user) else "/dashboard")
    return HTMLResponse(
        templates.get_template(template).render(**ctx), status_code=status_code
    )


@router.get("/", name="landing")
def landing(request: Request, db: Session = Depends(get_db)):
    plans = db.query(Plan).order_by(Plan.price_inr).all()
    posts = (
        db.query(BlogPost)
        .filter(BlogPost.is_published == True)  # noqa: E712
        .order_by(BlogPost.published_at.desc().nullslast(), BlogPost.id.desc())
        .limit(3)
        .all()
    )
    return _render(request, "landing.html", plans=plans, posts=posts, settings=settings)


@router.get("/pricing", name="pricing")
def pricing(request: Request, db: Session = Depends(get_db)):
    plans = db.query(Plan).order_by(Plan.price_inr).all()
    return _render(request, "pricing.html", plans=plans, settings=settings)


@router.get("/privacy", name="privacy")
def privacy(request: Request):
    return _render(request, "privacy.html", settings=settings)


@router.get("/terms", name="terms")
def terms(request: Request):
    return _render(request, "terms.html", settings=settings)


@router.get("/proof", name="proof")
def proof(request: Request, db: Session = Depends(get_db)):
    """Public, aggregate proof derived from stored pipeline rows only."""
    return _render(
        request,
        "proof.html",
        counters=signals.proof_counters(db),
        settings=settings,
    )


@router.get("/compare", name="compare")
def compare(request: Request, db: Session = Depends(get_db)):
    """Capability comparison backed by the same proof counters."""
    content = get_cms(db)
    return _render(
        request,
        "compare.html",
        comparison=content.get("comparison", {}),
        counters=signals.proof_counters(db),
        settings=settings,
    )
