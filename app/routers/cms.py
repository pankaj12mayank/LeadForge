"""Public CMS surfaces: blog, llms.txt, robots.txt and sitemap.xml."""

from __future__ import annotations

from datetime import datetime, timezone
from xml.sax.saxutils import escape

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from app.auth.deps import current_user, is_system_owner
from app.config import settings
from app.db import SessionLocal
from app.models import BlogPost
from app.services.cms import get_cms
from app.services.markdown import render_markdown
from app.services.plan_catalog import active_plans
from app.services.seo import absolute_url, llms_txt
from app.responses import not_found

router = APIRouter()


def _render(request: Request, template: str, **ctx) -> HTMLResponse:
    from app.main import templates

    ctx.setdefault("request", request)
    user = current_user(request)
    ctx.setdefault("user", user)
    ctx.setdefault("user_is_system_owner", is_system_owner(user))
    ctx.setdefault("workspace_url", "/admin" if is_system_owner(user) else "/dashboard")
    return HTMLResponse(templates.get_template(template).render(**ctx))


def _published_posts(db) -> list[BlogPost]:
    return (
        db.query(BlogPost)
        .filter(BlogPost.is_published == True)  # noqa: E712
        .order_by(BlogPost.published_at.desc().nullslast(), BlogPost.id.desc())
        .all()
    )


@router.get("/blog", response_class=HTMLResponse)
def blog_index(request: Request):
    db = SessionLocal()
    try:
        cms = get_cms(db)
        posts = _published_posts(db)
        cards = [
            {
                "post": post,
                "html": render_markdown(post.excerpt),
                "date": (post.published_at or post.created_at).strftime("%d %b %Y"),
            }
            for post in posts
        ]
        return _render(
            request,
            "blog.html",
            page_title=f"Blog — {cms['site']['name']}",
            page_description=cms["blog"]["subtitle"],
            cms_content=cms,
            cards=cards,
        )
    finally:
        db.close()


@router.get("/blog/{slug}", response_class=HTMLResponse)
def blog_post(request: Request, slug: str):
    db = SessionLocal()
    try:
        cms = get_cms(db)
        post = (
            db.query(BlogPost)
            .filter(BlogPost.slug == slug, BlogPost.is_published == True)  # noqa: E712
            .first()
        )
        if not post:
            return not_found(request, "That article was not found.")
        return _render(
            request,
            "blog_post.html",
            page_title=post.meta_title or f"{post.title} — {cms['site']['name']}",
            page_description=post.meta_description or post.excerpt,
            article=post,
            body_html=render_markdown(post.body),
            date=(post.published_at or post.created_at).strftime("%d %b %Y"),
            related=_published_posts(db)[:3],
        )
    finally:
        db.close()


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt():
    base = settings.BASE_URL.rstrip("/")
    return "\n".join([
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /auth/",
        "Disallow: /api/",
        "Disallow: /billing/",
        "Disallow: /jobs/",
        "Disallow: /dashboard",
        "Disallow: /leads",
        "Disallow: /searches",
        "",
        f"Sitemap: {base}/sitemap.xml",
        f"LLMS: {base}/llms.txt",
        "",
    ])


@router.get("/sitemap.xml", response_class=Response)
def sitemap_xml():
    db = SessionLocal()
    try:
        posts = _published_posts(db)
        today = datetime.now(timezone.utc).date().isoformat()
        paths = [
            ("/", "1.0", today),
            ("/pricing", "0.9", today),
            ("/blog", "0.9", today),
            ("/privacy", "0.3", today),
            ("/terms", "0.3", today),
        ]
        for post in posts:
            paths.append((f"/blog/{post.slug}", "0.8", (post.published_at or post.created_at).date().isoformat()))
        body = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        for path, priority, lastmod in paths:
            body.append(
                f"  <url><loc>{escape(absolute_url(path))}</loc><lastmod>{lastmod}</lastmod>"
                f"<changefreq>weekly</changefreq><priority>{priority}</priority></url>"
            )
        body.append("</urlset>")
        return Response(content="\n".join(body), media_type="application/xml")
    finally:
        db.close()


@router.get("/llms.txt", response_class=PlainTextResponse)
def llms_txt_route():
    db = SessionLocal()
    try:
        plans = active_plans(db)
        return PlainTextResponse(
            llms_txt(get_cms(db), _published_posts(db), plans),
            media_type="text/plain; charset=utf-8",
        )
    finally:
        db.close()
