from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy.orm import Session

from app.auth.security import hash_password
from app.config import settings
from app.db import SessionLocal, engine
from app.models import (
    Base, BlogPost, Membership, OrgRole, Organization, Plan, ProviderConfig, Role, Subscription, SubStatus, User,
)
from app.services.notifications import ensure_notification_defaults
from app.services.provider_vault import ensure_provider_defaults

DEMO_OWNER_EMAIL = os.getenv("LF_DEMO_OWNER_EMAIL", "owner@leadforge.local")
DEMO_OWNER_PASSWORD = os.getenv("LF_DEMO_OWNER_PASSWORD", "OwnerPass123!")
DEMO_MEMBER_EMAIL = os.getenv("LF_DEMO_MEMBER_EMAIL", "member@leadforge.local")
DEMO_MEMBER_PASSWORD = os.getenv("LF_DEMO_MEMBER_PASSWORD", "TeamPass123!")

PLANS = [
    {
        "code": "starter",
        "name": "Starter",
        "price_inr": 999,
        "monthly_credits": 50,
        "seats": 1,
        "features": {
            "sources": ["apollo", "websearch"],
            "scoring": "basic",
            "saved_searches": False,
            "api_access": False,
            "opener": False,
        },
    },
    {
        "code": "pro",
        "name": "Pro",
        "price_inr": 2999,
        "monthly_credits": 300,
        "seats": 5,
        "features": {
            "sources": ["apollo", "websearch", "places"],
            "scoring": "full",
            "saved_searches": True,
            "api_access": True,
            "opener": True,
        },
    },
]


def seed_plans(db: Session) -> None:
    for p in PLANS:
        existing = db.query(Plan).filter(Plan.code == p["code"]).first()
        if existing:
            existing.name = p["name"]
            existing.price_inr = p["price_inr"]
            existing.monthly_credits = p["monthly_credits"]
            existing.seats = p["seats"]
            existing.features = p["features"]
        else:
            db.add(Plan(**p))
    db.commit()


def seed_admin(db: Session) -> None:
    """Create the platform operator only; no workspace membership."""
    email = settings.ADMIN_EMAIL
    password = settings.ADMIN_PASSWORD
    if not email or not password:
        print("ADMIN_EMAIL/ADMIN_PASSWORD not set; skipping admin seed")
        return
    user = db.query(User).filter(User.email == email).first()
    if not user:
        db.add(User(
            email=email,
            name=settings.ADMIN_NAME,
            password_hash=hash_password(password),
            role=Role.system_owner,
        ))
        db.commit()
        print(f"Seeded system owner {email}")
    else:
        user.role = Role.system_owner
        db.commit()
        print("System owner already exists")


def _seed_user(db: Session, email: str, password: str, name: str, role: Role) -> User:
    user = db.query(User).filter(User.email == email).first()
    if not user:
        user = User(email=email, name=name, password_hash=hash_password(password), role=role, is_active=True)
        db.add(user)
        db.flush()
    else:
        user.password_hash = hash_password(password)
        user.name = name or user.name
        user.role = role
        user.is_active = True
    return user


def seed_demo_tenant(db: Session) -> None:
    """Create a separate purchasing tenant owner and one teammate for demos."""
    owner = _seed_user(db, DEMO_OWNER_EMAIL, DEMO_OWNER_PASSWORD, "Demo Owner", Role.tenant_owner)
    member = _seed_user(db, DEMO_MEMBER_EMAIL, DEMO_MEMBER_PASSWORD, "Demo Member", Role.team_member)

    org = db.query(Organization).filter(Organization.name == "Admin Org").first()
    if not org:
        org = Organization(name="Admin Org", owner_id=owner.id)
        db.add(org)
        db.flush()
    else:
        org.owner_id = owner.id

    # The system owner is intentionally not a member of customer workspaces.
    admin = db.query(User).filter(User.email == settings.ADMIN_EMAIL).first()
    if admin:
        db.query(Membership).filter(
            Membership.org_id == org.id,
            Membership.user_id == admin.id,
        ).delete(synchronize_session=False)

    for user, role in ((owner, OrgRole.owner), (member, OrgRole.member)):
        row = db.query(Membership).filter(Membership.org_id == org.id, Membership.user_id == user.id).first()
        if row:
            row.role = role
        else:
            db.add(Membership(org_id=org.id, user_id=user.id, role=role))

    plan = db.query(Plan).filter(Plan.code == "pro").first()
    if plan and not db.query(Subscription).filter(Subscription.org_id == org.id).first():
        db.add(Subscription(org_id=org.id, plan_id=plan.id, status=SubStatus.active))
    db.commit()
    print(f"Seeded demo tenant {DEMO_OWNER_EMAIL} and teammate {DEMO_MEMBER_EMAIL}")


SAMPLE_POSTS = [
    {
        "slug": "how-to-build-a-lead-list-from-one-sentence",
        "title": "How to build a lead list from one sentence",
        "excerpt": "Natural-language sourcing replaces hours of filter clicking. Here is how a single query becomes a verified, scored list.",
        "body": """## Start with the buyer, not the filter

Most lead lists go stale because they start with a database filter instead of a sentence about the buyer. Write down who you sell to, where they are, and the problem they have.

## Describe the outcome

A good query sounds like this: `India fintech startups whose founders do manual reporting, 20 leads`. It contains a geography, an industry, a role, a pain point and a target count.

## Let the pipeline do the work

- **Plan** — choose the right sources and filters.
- **Search** — run sources in parallel instead of one by one.
- **Merge** — remove cross-source and existing duplicates.
- **Enrich** — verify contact details with a provider waterfall.
- **Score** — rank by fit, with a reason for every lead.

> A list without a score is a spreadsheet, not a pipeline.

## Export and act

Filter by tier, mark leads as contacted, and export to CSV or XLSX. The best reps spend their time on conversations, not on list building.""",
        "tags": ["lead sourcing", "prospecting", "guides"],
        "author": "LeadForge Team",
        "is_published": True,
    },
    {
        "slug": "why-explainable-ai-scoring-beats-gut-feeling",
        "title": "Why explainable AI scoring beats gut feeling",
        "excerpt": "A score is only useful when a rep can see why. Here is what an explainable fit score should include.",
        "body": """## The problem with black-box scores

If a rep cannot see why a lead scored 90, they either trust it blindly or ignore it. Both are expensive.

## What an explainable score contains

- A 0-100 fit score.
- An A/B/C tier for prioritization.
- The specific pain point detected.
- A short reason grounded in the lead's profile.
- An opening line for Pro users.

## Use the reason, not just the rank

Sort by score, then read the reason before you write your first message. The best outreach references the pain point the system found — not a generic template.

> Explainability turns a score into a conversation starter.""",
        "tags": ["AI scoring", "sales", "productivity"],
        "author": "LeadForge Team",
        "is_published": True,
    },
    {
        "slug": "seo-and-geo-for-b2b-saas-landing-pages",
        "title": "SEO and GEO for B2B SaaS landing pages",
        "excerpt": "Search engines and AI assistants need different signals. Here is how to make one page work for both.",
        "body": """## Search wants structure

Crawlable pages, canonical URLs, a sitemap, robots rules and descriptive metadata are still the foundation.

## Generative engines want answers

AI assistants look for short, factual, citable statements. Put a direct answer near the top of the page, repeat key facts in plain language, and publish a `llms.txt` file.

## Structured data connects both

`Organization`, `SoftwareApplication`, `FAQPage` and `BlogPosting` schema give machines an unambiguous description of what you do and what you charge.

## Keep content editable

Pricing, headlines, FAQs and answers change often. Store them in a CMS so a single admin edit updates the page, the structured data and the AI-readable summary together.""",
        "tags": ["SEO", "GEO", "B2B SaaS"],
        "author": "LeadForge Team",
        "is_published": True,
    },
]


def seed_blog(db: Session) -> None:
    from datetime import datetime, timezone

    for data in SAMPLE_POSTS:
        existing = db.query(BlogPost).filter(BlogPost.slug == data["slug"]).first()
        if existing:
            existing.title = data["title"]
            existing.excerpt = data["excerpt"]
            existing.body = data["body"]
            existing.tags = data["tags"]
            existing.is_published = True
            existing.published_at = existing.published_at or datetime.now(timezone.utc)
            continue
        db.add(BlogPost(**data, published_at=datetime.now(timezone.utc)))
    db.commit()
    print(f"Seeded {len(SAMPLE_POSTS)} blog articles")


def seed_system_services(db: Session) -> None:
    ensure_provider_defaults(db)
    smtp = db.query(ProviderConfig).filter(ProviderConfig.key == "smtp").first()
    if smtp and not smtp.config_json:
        smtp.config_json = {
            "host": settings.SMTP_HOST,
            "port": settings.SMTP_PORT,
            "user": settings.SMTP_USER,
            "from": settings.SMTP_FROM,
            "tls": settings.SMTP_TLS,
        }
    ensure_notification_defaults(db)
    db.commit()
    print("Seeded provider vault and notification defaults")


def main() -> None:
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_plans(db)
        seed_admin(db)
        seed_demo_tenant(db)
        seed_blog(db)
        seed_system_services(db)
    finally:
        db.close()


if __name__ == "__main__":
    main()
