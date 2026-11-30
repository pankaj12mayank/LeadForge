"""Structured-data and metadata helpers for SEO + GEO (generative engines)."""

from __future__ import annotations

from typing import Any

from app.config import settings
from app.models import BlogPost


def absolute_url(path: str) -> str:
    return settings.BASE_URL.rstrip("/") + "/" + path.lstrip("/")


def page_meta(cms: dict[str, Any], title: str | None = None, description: str | None = None, path: str = "") -> dict[str, str]:
    seo = cms.get("seo", {})
    site = cms.get("site", {})
    return {
        "title": title or seo.get("title") or site.get("name", "LeadForge"),
        "description": description or seo.get("description") or site.get("description", ""),
        "canonical": absolute_url(path),
        "keywords": seo.get("keywords", ""),
        "og_image": absolute_url(seo["og_image"]) if seo.get("og_image") else "",
        "site_name": site.get("name", "LeadForge"),
        "twitter": seo.get("twitter_handle", ""),
    }


def json_ld(cms: dict[str, Any], path: str = "", post: BlogPost | None = None) -> dict[str, Any]:
    """Schema.org graph: Organization, WebSite, SoftwareApplication, WebPage, FAQ, Article."""
    site = cms.get("site", {})
    geo = cms.get("geo", {})
    seo = cms.get("seo", {})
    name = site.get("name", "LeadForge")
    url = settings.BASE_URL.rstrip("/")

    graph: list[dict[str, Any]] = [
        {
            "@type": "Organization",
            "@id": url + "/#organization",
            "name": name,
            "url": url,
            "description": site.get("description", ""),
            "email": site.get("support_email", ""),
            "foundingDate": geo.get("founded"),
        },
        {
            "@type": "WebSite",
            "@id": url + "/#website",
            "url": url,
            "name": name,
            "publisher": {"@id": url + "/#organization"},
            "inLanguage": "en",
        },
        {
            "@type": "SoftwareApplication",
            "@id": url + "/#software",
            "name": name,
            "applicationCategory": geo.get("category", "BusinessApplication"),
            "operatingSystem": "Web",
            "url": url,
            "description": geo.get("answer", ""),
            "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD", "description": "14-day free trial with 25 credits, no card required"},
        },
        {
            "@type": "WebPage",
            "@id": absolute_url(path) + "#webpage",
            "url": absolute_url(path),
            "name": (post.meta_title if post and post.meta_title else seo.get("title", name)),
            "description": (post.meta_description if post and post.meta_description else seo.get("description", "")),
            "isPartOf": {"@id": url + "/#website"},
            "about": {"@id": url + "/#software"},
        },
    ]

    faqs = geo.get("faqs", [])
    if faqs:
        graph.append({
            "@type": "FAQPage",
            "@id": url + "/#faq",
            "mainEntity": [
                {"@type": "Question", "name": item.get("q", ""), "acceptedAnswer": {"@type": "Answer", "text": item.get("a", "")}}
                for item in faqs
                if item.get("q") and item.get("a")
            ],
        })

    if post is not None:
        graph.append({
            "@type": "BlogPosting",
            "@id": absolute_url(path) + "#article",
            "headline": post.title,
            "description": post.excerpt or post.meta_description or "",
            "datePublished": post.published_at.isoformat() if post.published_at else post.created_at.isoformat(),
            "dateModified": post.updated_at.isoformat(),
            "author": {"@type": "Person", "name": post.author},
            "publisher": {"@id": url + "/#organization"},
            "mainEntityOfPage": {"@id": absolute_url(path) + "#webpage"},
            "keywords": ", ".join(post.tags or []),
            "image": absolute_url(post.cover_url) if post.cover_url else None,
        })

    return {"@context": "https://schema.org", "@graph": graph}


def llms_txt(cms: dict[str, Any], posts: list[BlogPost], plans: list[Any] | None = None) -> str:
    """AI-friendly plain-text summary of the site (Generative Engine Optimization)."""
    site = cms.get("site", {})
    geo = cms.get("geo", {})
    lines = [
        f"# {site.get('name', 'LeadForge')}",
        "",
        f"> {site.get('tagline', '')}",
        "",
        "## Answer",
        geo.get("answer", ""),
        "",
        "## Summary",
        geo.get("summary", ""),
        "",
        "## Category",
        geo.get("category", ""),
        "",
        "## Key facts",
        "- Free trial: 14 days, 25 credits, no credit card required.",
    ]
    if plans:
        for plan in sorted(plans, key=lambda p: int(getattr(p, "price_usd_monthly", 0) or getattr(p, "price_inr", 0) or 0)):
            usd = int(getattr(plan, "price_usd_monthly", 0) or 0)
            inr = int(getattr(plan, "price_inr", 0) or 0)
            price = f"${usd}/month" if usd else (f"{inr} INR/month" if inr else "custom pricing")
            lines.append(
                f"- {getattr(plan, 'name', 'Plan')}: {price}, "
                f"{getattr(plan, 'monthly_credits', 0)} credits, {getattr(plan, 'seats', 1)} seat(s)."
            )
    lines += [
        "- One credit is charged per delivered lead; unused credits are refunded.",
        "- Exports: CSV and XLSX. Data sources are configured by the operator.",
        "- Multi-tenant: every search and lead is scoped to an organization.",
        "",
        "## Frequently asked questions",
    ]
    for item in geo.get("faqs", []):
        lines.append(f"Q: {item.get('q', '')}")
        lines.append(f"A: {item.get('a', '')}")
        lines.append("")
    lines += ["## Guides"]
    for post in posts:
        lines.append(f"- {post.title}: {settings.BASE_URL.rstrip('/')}/blog/{post.slug}")
    lines += ["", "## Canonical pages", f"- Home: {settings.BASE_URL.rstrip('/')}/", f"- Pricing: {settings.BASE_URL.rstrip('/')}/pricing", f"- Blog: {settings.BASE_URL.rstrip('/')}/blog", f"- Privacy: {settings.BASE_URL.rstrip('/')}/privacy", f"- Terms: {settings.BASE_URL.rstrip('/')}/terms", ""]
    return "\n".join(lines)
