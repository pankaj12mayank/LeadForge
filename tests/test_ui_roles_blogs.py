from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth.deps import (
    current_membership, current_org_id, require_admin, require_user,
)
from app.db import get_db
from app.main import app
from app.models import (
    BlogPost, CreditLedger, Job, JobStatus, Lead, Membership, OrgRole,
    Organization, Payment, Plan, Role, Search, Subscription, SubStatus, User,
)


def _setup_workspace(db, *, user_role: Role, org_role: OrgRole):
    tag = uuid.uuid4().hex[:8]
    user = User(
        email=f"{org_role.value}-{tag}@x.test",
        password_hash="x",
        name=f"User {tag}",
        role=user_role,
    )
    db.add(user)
    db.flush()

    owner = user
    if org_role == OrgRole.member:
        owner = User(
            email=f"owner-{tag}@x.test",
            password_hash="x",
            name=f"Owner {tag}",
            role=Role.tenant_owner,
        )
        db.add(owner)
        db.flush()

    org = Organization(name=f"Workspace {tag}", owner_id=owner.id)
    db.add(org)
    db.flush()

    if org_role == OrgRole.member:
        db.add(Membership(user_id=owner.id, org_id=org.id, role=OrgRole.owner))
    membership = Membership(user_id=user.id, org_id=org.id, role=org_role)
    db.add(membership)

    plan = db.query(Plan).filter(Plan.code == "pro").first()
    if not plan:
        plan = Plan(
            code="pro",
            name="Pro",
            price_inr=2999,
            monthly_credits=250,
            seats=5,
            features={"scoring": "full", "opener": True, "api_access": True, "saved_searches": True},
        )
        db.add(plan)
        db.flush()

    db.add(Subscription(org_id=org.id, plan_id=plan.id, status=SubStatus.active))
    db.add(CreditLedger(org_id=org.id, delta=42, reason="seed"))
    db.commit()
    return user, org, membership


def test_admin_pages_work_and_bugs_are_fixed(db):
    admin_user, org, membership = _setup_workspace(
        db, user_role=Role.system_owner, org_role=OrgRole.owner
    )
    pay = Payment(
        org_id=org.id,
        provider="razorpay",
        provider_order_id=f"order_findme_{uuid.uuid4().hex[:6]}",
        provider_payment_id=f"pay_findme_{uuid.uuid4().hex[:6]}",
        status="captured",
        amount_inr=999,
        credits=50,
        credits_granted=50,
        idempotency_key=f"order:{uuid.uuid4().hex}",
    )
    db.add(pay)
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_admin] = lambda: admin_user
    try:
        with TestClient(app) as client:
            overview = client.get("/admin")
            assert overview.status_code == 200
            assert "sample data" not in overview.text

            users = client.get("/admin/users")
            assert users.status_code == 200
            assert 'onclick="lfCloseModal(\'grant-credits-modal\')"' not in users.text
            assert 'OrgRole.' not in users.text

            jobs = client.get("/admin/jobs?status=failed")
            assert jobs.status_code == 200
            assert "All jobs" in jobs.text and "Failed" in jobs.text

            plans = client.get("/admin/plans")
            assert plans.status_code == 200

            ai = client.get("/admin/ai-providers")
            assert ai.status_code == 200
            assert 'id="lf-ai-models-wrap"' in ai.text

            # Payment search uses OR across order_id / payment_id / org name.
            payments = client.get(f"/admin/payments?q={pay.provider_order_id}")
            assert payments.status_code == 200
            assert pay.provider_payment_id in payments.text

            cms = client.get("/admin/cms")
            assert cms.status_code == 200
            assert '<main class="lf-cms-main">' not in cms.text

            notif = client.get("/admin/notifications")
            assert notif.status_code == 200
            assert 'formaction="/admin/notifications/smtp/test"' in notif.text
            assert '<form method="post" action="/admin/notifications/smtp/test"' not in notif.text

            audit = client.get("/admin/audit")
            assert audit.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_owner_workspace_ui_and_relationships(db):
    owner, org, membership = _setup_workspace(
        db, user_role=Role.tenant_owner, org_role=OrgRole.owner
    )
    search = Search(org_id=org.id, user_id=owner.id, query="Fintech founders in Mumbai")
    db.add(search)
    db.flush()
    job = Job(org_id=org.id, search_id=search.id, type="search", status=JobStatus.done, result_summary={"target_count": 10, "collected": 8})
    db.add(job)
    lead = Lead(
        org_id=org.id,
        search_id=search.id,
        name="Aarav Mehta",
        title="CEO",
        company="FinFlow",
        email="aarav@finflow.test",
        score=91,
        tier="hot",
        pain_point="Manual reporting",
        reason="Strong ICP match",
        opener="Hi Aarav, saw FinFlow's growth...",
        status="new",
    )
    db.add(lead)
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_user] = lambda: owner
    app.dependency_overrides[current_membership] = lambda: membership
    app.dependency_overrides[current_org_id] = lambda: org.id
    try:
        with TestClient(app) as client:
            dash = client.get("/dashboard")
            assert dash.status_code == 200
            assert "Fintech founders in Mumbai" in dash.text
            assert "Workspace Owner" in dash.text
            assert "Credit Wallet" in dash.text

            leads = client.get("/leads")
            assert leads.status_code == 200
            assert "Aarav Mehta" in leads.text
            assert "Manual reporting" in leads.text
            assert "Hi Aarav, saw FinFlow" in leads.text
            assert 'hx-get="/leads"' in leads.text

            searches = client.get("/searches")
            assert searches.status_code == 200
            assert "Searches &amp; Jobs" in searches.text
            assert f"View Job #{job.id}" in searches.text

            job_page = client.get(f"/jobs/{job.id}")
            assert job_page.status_code == 200
            assert f"Job #{job.id}" in job_page.text
            assert "Fintech founders in Mumbai" in job_page.text

            team = client.get("/team")
            assert team.status_code == 200
            assert "Add a team member" in team.text
            assert "42" in team.text

            portal = client.get("/billing/portal")
            assert portal.status_code == 200
            assert "Credit wallet" in portal.text
            assert "AI outreach openers" in portal.text

            wallet = client.get("/billing/wallet")
            assert wallet.status_code == 200
            assert "42" in wallet.text
    finally:
        app.dependency_overrides.clear()


def test_member_workspace_ui_and_permissions(db):
    member, org, membership = _setup_workspace(
        db, user_role=Role.team_member, org_role=OrgRole.member
    )

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_user] = lambda: member
    app.dependency_overrides[current_membership] = lambda: membership
    app.dependency_overrides[current_org_id] = lambda: org.id
    try:
        with TestClient(app) as client:
            team = client.get("/team")
            assert team.status_code == 200
            assert "Team Member" in team.text
            assert "Add a team member" not in team.text

            portal = client.get("/billing/portal")
            assert portal.status_code == 200
            assert "Owner-managed billing" in portal.text

            wallet = client.get("/billing/wallet")
            assert wallet.status_code == 200
            assert "Owner-managed top-ups" in wallet.text
            assert "42" in wallet.text

            # Member cannot mutate team or billing
            add_resp = client.post(
                "/team/add",
                data={"email": "new@x.test", "name": "New", "password": "password123"},
                headers={"Accept": "application/json"},
            )
            assert add_resp.status_code == 403
            sub_resp = client.post(
                "/billing/subscribe",
                data={"plan_code": "pro"},
                headers={"Accept": "application/json"},
            )
            assert sub_resp.status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_blogs_public_and_admin_studio(db):
    admin_user, _, _ = _setup_workspace(
        db, user_role=Role.system_owner, org_role=OrgRole.owner
    )
    tag = uuid.uuid4().hex[:6]
    p1 = BlogPost(
        slug=f"first-guide-{tag}",
        title="First Lead Guide",
        excerpt="How to find B2B leads cleanly.",
        body="## Step one\n\nWrite clear queries to source B2B leads fast.",
        author="Editorial",
        tags=["b2b", "sourcing"],
        is_published=True,
    )
    p2 = BlogPost(
        slug=f"second-guide-{tag}",
        title="Second Lead Guide",
        excerpt="Scoring leads with AI.",
        body="## Step two\n\nScore every lead accurately.",
        author="Editorial",
        tags=["scoring"],
        is_published=True,
    )
    db.add_all([p1, p2])
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_admin] = lambda: admin_user
    try:
        with TestClient(app) as client:
            blog_list = client.get("/admin/blog")
            assert blog_list.status_code == 200
            assert "First Lead Guide" in blog_list.text

            edit_page = client.get(f"/admin/blog/{p1.id}/edit")
            assert edit_page.status_code == 200
            assert "CONTENT STUDIO" in edit_page.text

            preview = client.post("/admin/blog/preview", data={"title": "Preview Title", "body": "## Heading\n\nBody text"})
            assert preview.status_code == 200
            assert "Preview Title" in preview.text
            assert "<h2>Heading</h2>" in preview.text

            pub_index = client.get("/blog")
            assert pub_index.status_code == 200
            assert "First Lead Guide" in pub_index.text
            assert "blog-index-search" in pub_index.text
            assert "lfToggleTheme()" in pub_index.text

            pub_post = client.get(f"/blog/{p1.slug}")
            assert pub_post.status_code == 200
            assert "First Lead Guide" in pub_post.text
            assert "Second Lead Guide" in pub_post.text
            assert "lf-copy-article-link" in pub_post.text
            # Current post should not appear in "More from the blog"
            related_section = pub_post.text.split("More from the blog", 1)[1]
            assert f"/blog/{p1.slug}" not in related_section
    finally:
        app.dependency_overrides.clear()


def test_fixed_sidebar_shell_prevents_main_content_wrapping():
    from pathlib import Path
    css = (Path(__file__).resolve().parents[1] / "app" / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    assert "position: fixed; top: 0; left: 0; bottom: 0;" in css
    assert "margin-left: var(--lf-sidebar-w);" in css
    assert ".lf-app-shell { --lf-sidebar-w: 260px; display: block;" in css
