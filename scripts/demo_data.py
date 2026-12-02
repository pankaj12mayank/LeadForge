"""Seed realistic sample data for local demos.

Idempotent: run it again and it will tell you the demo data is already there.
This only touches the local database configured in .env — never use in prod.

    python -m scripts.demo_data
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings
from app.db import SessionLocal
from app.models import (
    AuditLog,
    CreditLedger,
    Job,
    JobStatus,
    Lead,
    Organization,
    Search,
    User,
)

DEMO_QUERIES = [
    "India fintech startups whose founders do manual reporting, 20 leads",
    "Series A SaaS companies in Bengaluru hiring their first sales lead",
    "D2C brands in India using Shopify with 10-50 employees",
]


def _lead(name, title, company, domain, email, location, source, score, tier, pain, reason, opener):
    return dict(
        name=name,
        title=title,
        company=company,
        domain=domain,
        email=email,
        email_status="verified" if score >= 80 else "guessed",
        phone=f"+91 98{score} {40000 + score}",
        linkedin_url=f"https://www.linkedin.com/in/{name.lower().replace(' ', '-')}",
        location=location,
        source=source,
        score=score,
        tier=tier,
        pain_point=pain,
        reason=reason,
        opener=opener,
        status="new",
        raw={"demo": True},
    )


LEADS = [
    _lead("Ananya Rao", "Founder & CEO", "RazorpayX", "razorpayx.com", "ananya@razorpayx.com", "Bengaluru, India", "apollo", 96, "A", "Manual MIS reporting every Monday", "Founder-led sales with no dedicated RevOps; high fit for automated lead sourcing.", "Hi Ananya — saw RazorpayX is still stitching MIS reports by hand. We can deliver a scored founder list weekly."),
    _lead("Vikram Mehta", "VP Sales", "Zerodha", "zerodha.com", "vikram@zerodha.com", "Bengaluru, India", "websearch", 92, "A", "Sales team spends 6 hrs/week on list building", "Owns a 12-person sales team and actively buys data enrichment tools.", "Vikram — your team could reclaim 6 hours a week with pre-scored, verified lead lists."),
    _lead("Priya Nair", "Co-founder", "CRED", "cred.club", "priya@cred.club", "Mumbai, India", "apollo", 89, "A", "Manual reporting blocks investor updates", "Early-stage fintech with fast growth and lean operations.", "Priya — we can automate the weekly investor-update data pull for CRED."),
    _lead("Rohan Kapoor", "Head of Growth", "PhonePe", "phonepe.com", "rohan@phonepe.com", "Bengaluru, India", "places", 86, "A", "High outbound volume, low reply rate", "Growth leader with budget and a stated need for better targeting.", "Rohan — intent-scored lists could lift reply rates without adding headcount."),
    _lead("Neha Sharma", "Founder", "Sahaj Finance", "sahajfin.com", "neha@sahajfin.com", "Delhi, India", "websearch", 81, "B", "Founder doing manual prospect research", "Growing lender, lean team, founder still owns sourcing.", "Neha — stop spending Friday nights on prospect spreadsheets."),
    _lead("Amit Desai", "Director of Operations", "Slice", "sliceit.com", "amit@sliceit.com", "Mumbai, India", "apollo", 78, "B", "Fragmented CRM data", "Ops leader consolidating tools; mid-fit on timing.", "Amit — we can enrich and dedupe your CRM before your next campaign."),
    _lead("Sneha Iyer", "Marketing Lead", "Razorpay", "razorpay.com", "sneha@razorpay.com", "Bengaluru, India", "websearch", 74, "B", "Campaign lists go stale quickly", "Marketing owner running high-volume campaigns.", "Sneha — keep every campaign list fresh with auto-refreshed saved searches."),
    _lead("Karan Malhotra", "CEO", "Jar", "jar.app", "karan@jar.app", "Hyderabad, India", "places", 69, "B", "Small team, no RevOps", "Early-stage company, limited budget but clear pain.", "Karan — a weekly scored list can replace your manual sourcing hours."),
    _lead("Ishita Gupta", "Revenue Operations Manager", "Groww", "groww.in", "ishita@groww.in", "Bengaluru, India", "apollo", 64, "C", "Tooling evaluation in progress", "RevOps role exists but no current buying signal.", "Ishita — happy to share how teams cut list-building time by 70%."),
    _lead("Manish Verma", "Business Head", "Paytm Money", "paytmmoney.com", "manish@paytmmoney.com", "Noida, India", "websearch", 58, "C", "Large incumbent, slow process", "Enterprise account; long sales cycle, lower fit.", "Manish — sharing a quick benchmark on lead-source coverage."),
    _lead("Tara Krishnan", "Growth Manager", "Fi Money", "fimoney.com", "tara@fimoney.com", "Mumbai, India", "places", 52, "C", "Experiment-driven team", "Growth team exploring new channels.", "Tara — could a verified lead feed support your next experiment?"),
    _lead("Dev Patel", "Founder", "Navi", "navi.com", "dev@navi.com", "Bengaluru, India", "websearch", 47, "C", "In-house data team", "Already has internal data capability; low fit.", "Dev — reaching out in case external coverage is useful."),
]


def main() -> None:
    if settings.is_prod:
        raise SystemExit(
            "scripts.demo_data is for local demos only; refusing to run with APP_ENV=prod."
        )
    db = SessionLocal()
    try:
        org = db.query(Organization).filter(Organization.name == "Admin Org").first()
        if not org:
            raise SystemExit("Run `python -m scripts.seed` first")
        user = db.query(User).filter(User.id == org.owner_id).first()

        already = [l for l in db.query(Lead).filter(Lead.org_id == org.id).all() if (l.raw or {}).get("demo")]
        if already:
            print("Demo data already seeded")
            return

        now = datetime.now(timezone.utc)
        db.add(CreditLedger(org_id=org.id, delta=250, reason="demo credits"))

        searches = []
        for i, query in enumerate(DEMO_QUERIES):
            search = Search(
                org_id=org.id,
                user_id=user.id,
                query=query,
                is_saved=(i == 0),
                schedule_cron="0 9 * * 1" if i == 0 else None,
                plan_json={"sources": ["apollo", "websearch"]},
                created_at=now - timedelta(days=12 - i * 4),
            )
            db.add(search)
            searches.append(search)
        db.flush()

        jobs = [
            Job(org_id=org.id, search_id=searches[0].id, type="search", status=JobStatus.done,
                result_summary={"target_count": 20, "collected": 34, "deduplicated": 28, "delivered": 12, "credits_used": 12},
                attempts=1, created_at=now - timedelta(days=5, hours=3)),
            Job(org_id=org.id, search_id=searches[1].id, type="search", status=JobStatus.done,
                result_summary={"target_count": 10, "collected": 19, "deduplicated": 16, "delivered": 10, "credits_used": 10},
                attempts=1, created_at=now - timedelta(days=2, hours=6)),
            Job(org_id=org.id, search_id=searches[2].id, type="saved_search", status=JobStatus.running,
                result_summary={"target_count": 10}, attempts=1, created_at=now - timedelta(minutes=8)),
            Job(org_id=org.id, search_id=searches[0].id, type="saved_search", status=JobStatus.queued,
                result_summary={"target_count": 10}, created_at=now - timedelta(minutes=2)),
            Job(org_id=org.id, search_id=searches[1].id, type="search", status=JobStatus.failed,
                result_summary={"target_count": 10}, attempts=3,
                error="Apollo provider timed out after 3 attempts", created_at=now - timedelta(days=1)),
        ]
        for job in jobs:
            db.add(job)
        db.flush()

        for i, data in enumerate(LEADS):
            db.add(Lead(
                org_id=org.id,
                search_id=searches[i % len(searches)].id,
                created_at=now - timedelta(days=(i % 6) * 4, hours=i),
                **data,
            ))

        for action, target in [
            ("user.login", user.email),
            ("job.created", f"job #{jobs[0].id}"),
            ("job.completed", f"job #{jobs[0].id}"),
            ("credits.granted", org.name),
        ]:
            db.add(AuditLog(actor_id=user.id, action=action, target=target, meta={"demo": True}))

        db.commit()
        print(f"Seeded {len(LEADS)} leads, {len(jobs)} jobs, {len(searches)} searches for {org.name}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
