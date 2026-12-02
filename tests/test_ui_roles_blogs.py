from __future__ import annotations

import uuid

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

    if not db.query(Plan).filter(Plan.code == "growth").first():
        db.add(
            Plan(
                code="growth",
                name="Growth",
                price_inr=2999,
                price_usd_monthly=79,
                price_usd_annual=790,
                monthly_credits=250,
                seats=5,
                sort_order=20,
                is_active=True,
                features={"scoring": "full", "opener": True, "api_access": True, "saved_searches": True},
            )
        )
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
            assert "Billing &amp; Plan" in dash.text
            assert "Credit Wallet" not in dash.text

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
            assert "Payment transactions" in portal.text
            assert "AI outreach openers" in portal.text
            assert "Credit wallet" not in portal.text

            # Wallet route is completely removed.
            wallet = client.get("/billing/wallet", headers={"Accept": "application/json"})
            assert wallet.status_code == 404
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
            dash = client.get("/dashboard")
            assert dash.status_code == 200
            assert "Team Member" in dash.text
            assert "/billing/portal" not in dash.text
            assert "Credit Wallet" not in dash.text

            team = client.get("/team")
            assert team.status_code == 200
            assert "Your Workspace Admin" in team.text
            assert "Add a team member" not in team.text
            assert "Upgrade plan" not in team.text

            # Member is completely blocked from billing, team mutations, and admin
            portal = client.get("/billing/portal", headers={"Accept": "application/json"})
            assert portal.status_code == 403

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
            admin_resp = client.get("/admin", headers={"Accept": "application/json"})
            assert admin_resp.status_code == 403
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


def test_plan_payment_activates_subscription_and_grants_plan_credits(db):
    from app.services import payments as payments_service
    from app.services import wallet as wallet_service

    owner, org, _ = _setup_workspace(
        db, user_role=Role.tenant_owner, org_role=OrgRole.owner
    )
    starter = db.query(Plan).filter(Plan.code == "starter").first()
    if not starter:
        starter = Plan(code="starter", name="Starter", price_inr=999, monthly_credits=50, seats=1, features={})
        db.add(starter)
        db.flush()
    pro = db.query(Plan).filter(Plan.code == "pro").first()
    sub = db.query(Subscription).filter(Subscription.org_id == org.id).first()
    sub.plan_id = starter.id
    sub.status = SubStatus.trialing
    db.commit()

    payment = Payment(
        org_id=org.id,
        plan_id=pro.id,
        provider="razorpay",
        provider_order_id=f"order_plan_{uuid.uuid4().hex[:8]}",
        status="created",
        amount_inr=pro.price_inr,
        currency="INR",
        credits=pro.monthly_credits,
        idempotency_key=f"order:plan_{uuid.uuid4().hex[:8]}",
    )
    db.add(payment)
    db.commit()

    before_credits = wallet_service.get_credits(org.id, db)
    payments_service.confirm_checkout(db, payment, f"pay_plan_{uuid.uuid4().hex[:8]}")

    db.refresh(sub)
    assert sub.plan_id == pro.id
    assert sub.status == SubStatus.active
    assert wallet_service.get_credits(org.id, db) == before_credits + pro.monthly_credits


def test_provider_view_honest_three_state_and_env_visibility(db, monkeypatch):
    from app.config import settings
    from app.models import ProviderConfig
    from app.services.crypto import encrypt_secret
    from app.services.provider_vault import ensure_provider_defaults, provider_view

    ensure_provider_defaults(db)
    db.commit()

    row = db.query(ProviderConfig).filter(ProviderConfig.key == "serper").first()
    assert row is not None
    monkeypatch.setattr(settings, "SERPER_API_KEY", None)
    row.enabled = True
    row.secret_ciphertext = None
    row.last_test_status = None

    v_missing = provider_view(row)
    assert v_missing["status_state"] == "needs_key"
    assert v_missing["status_label"] == "Needs API key"
    assert v_missing["is_ready"] is False
    assert v_missing["key_source"] == "none"

    monkeypatch.setattr(settings, "SERPER_API_KEY", "env-serper-secret-9999")
    v_env = provider_view(row)
    assert v_env["status_state"] == "ready"
    assert v_env["status_label"] == "Active & Ready"
    assert v_env["is_ready"] is True
    assert v_env["key_source"] == "env"
    assert v_env["has_secret"] is True
    assert v_env["has_db_secret"] is False
    assert v_env["secret_mask"] == "Configured via .env"

    row.last_test_status = "failed"
    v_failed = provider_view(row)
    assert v_failed["status_state"] == "failed"
    assert v_failed["status_label"] == "Test failed"
    assert v_failed["is_ready"] is False

    row.enabled = False
    v_disabled = provider_view(row)
    assert v_disabled["status_state"] == "disabled"
    assert v_disabled["status_label"] == "Disabled"
    assert v_disabled["is_ready"] is False

    monkeypatch.setattr(settings, "SERPER_API_KEY", None)
    row.enabled = True
    row.last_test_status = None
    row.secret_ciphertext = encrypt_secret("vault-secret-123456")
    v_vault = provider_view(row)
    assert v_vault["key_source"] == "vault"
    assert v_vault["has_db_secret"] is True
    assert v_vault["status_state"] == "ready"


def test_ssrf_validate_external_url():
    from app.services.provider_tests import validate_external_url

    assert validate_external_url("https://api.example.com/v1/leads")[0] is True
    assert validate_external_url("http://api.example.com/v1/leads")[0] is False
    assert validate_external_url("https://localhost/admin")[0] is False
    assert validate_external_url("https://127.0.0.1/api")[0] is False
    assert validate_external_url("https://10.0.0.5/hook")[0] is False
    assert validate_external_url("https://169.254.169.254/latest/meta-data/")[0] is False


def test_admin_provider_toggle_and_ssrf_guard(db):
    from app.models import ProviderConfig
    from app.services.provider_vault import ensure_provider_defaults

    ensure_provider_defaults(db)
    db.commit()

    admin_user, admin_org, _ = _setup_workspace(
        db, user_role=Role.system_owner, org_role=OrgRole.owner
    )
    row = db.query(ProviderConfig).filter(ProviderConfig.key == "apollo").first()
    initial_enabled = bool(row.enabled)

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_admin] = lambda: admin_user
    try:
        with TestClient(app) as client:
            toggle_resp = client.post(f"/admin/providers/{row.id}/toggle", follow_redirects=False)
            assert toggle_resp.status_code == 303
            db.refresh(row)
            assert bool(row.enabled) is (not initial_enabled)

            bad_key = f"ssrf_{uuid.uuid4().hex[:6]}"
            ssrf_resp = client.post(
                "/admin/providers/new",
                data={
                    "key": bad_key,
                    "display_name": "Evil Internal Source",
                    "kind": "custom",
                    "category": "Custom",
                    "base_url": "http://127.0.0.1:8080/internal",
                    "api_key": "",
                    "config_json": "{}",
                },
                follow_redirects=False,
            )
            assert ssrf_resp.status_code == 303
            assert db.query(ProviderConfig).filter(ProviderConfig.key == bad_key).first() is None

            page = client.get("/admin/providers")
            assert page.status_code == 200
            assert "Email enrichment" in page.text
            assert "Needs API Key" in page.text
    finally:
        app.dependency_overrides.clear()


def test_custom_rest_source_and_skrapp_enrichment(monkeypatch):
    import asyncio
    from app.services import enrich
    from app.services.provider_vault import ProviderSnapshot
    from app.services.sources.custom import CustomRESTSource

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None, headers=None):
            if "skrapp.io" in url:
                return FakeResp(200, {"email": "rhea@acme.io", "accuracy": "valid"})
            return FakeResp(
                200,
                {
                    "data": {
                        "items": [
                            {
                                "name": "Rhea Sen",
                                "title": "Head of Growth",
                                "company": "Acme Pay",
                                "domain": "acmepay.io",
                                "location": "Bengaluru",
                            }
                        ]
                    }
                },
            )

    monkeypatch.setattr("app.services.sources.custom.httpx.AsyncClient", FakeClient)
    monkeypatch.setattr("app.services.enrich.httpx.AsyncClient", FakeClient)

    src = CustomRESTSource(
        ProviderSnapshot(
            key="custom_dir",
            name="Custom Directory",
            kind="custom",
            enabled=True,
            base_url="https://api.example.com/leads",
            api_key="tok-123",
            config={"results_path": "data.items", "query_param": "q"},
        )
    )
    rows = asyncio.run(src.search({"keywords": ["fintech"]}, limit=5))
    assert len(rows) == 1
    assert rows[0]["name"] == "Rhea Sen"
    assert rows[0]["domain"] == "acmepay.io"

    email = asyncio.run(enrich._skrapp_email("skrapp-key", "acmepay.io", "Rhea Sen"))
    assert email == "rhea@acme.io"


def test_system_email_templates_and_triggers(db, monkeypatch):
    from app.routers import billing as billing_router
    from app.services import notifications as notif
    from app.services import payments as payments_service
    from app import worker

    sent = []

    def fake_send(to, subject, body, *, html=None, smtp=None):
        sent.append({"to": to, "subject": subject, "body": body, "html": html or ""})
        return True

    monkeypatch.setattr("app.services.email.send_email", fake_send)

    expected_keys = {
        "welcome_signup",
        "password_reset",
        "team_invite",
        "job_done",
        "job_failed",
        "subscription_activated",
        "payment_receipt",
        "payment_failed",
        "trial_ending",
        "trial_expired",
        "dunning_1",
        "dunning_2",
        "dunning_3",
        "subscription_canceled",
        "subscription_paused",
        "payment_action_required",
    }
    assert set(notif.DEFAULT_EVENTS.keys()) == expected_keys
    assert set(notif.DEFAULT_TEMPLATES.keys()) == expected_keys

    templates = notif.get_templates(db)
    assert {t.key for t in templates}.issuperset(expected_keys)
    for t in templates:
        subj, txt, html = notif.render_template(t, {})
        assert subj and txt and html
        assert "Powered by" in html and "SSP" in html

    owner, org, _ = _setup_workspace(
        db, user_role=Role.tenant_owner, org_role=OrgRole.owner
    )
    pro = db.query(Plan).filter(Plan.code == "pro").first()
    search = Search(org_id=org.id, user_id=owner.id, query="fintech founders")
    db.add(search)
    db.flush()
    job = Job(org_id=org.id, search_id=search.id, type="search", status=JobStatus.running)
    db.add(job)
    payment = Payment(
        org_id=org.id,
        plan_id=pro.id,
        provider="razorpay",
        provider_order_id=f"ord_fail_{uuid.uuid4().hex[:6]}",
        status="created",
        amount_inr=pro.price_inr,
        currency="INR",
        credits=pro.monthly_credits,
        idempotency_key=f"ord_fail_{uuid.uuid4().hex[:6]}",
    )
    db.add(payment)
    db.commit()

    worker._done_job(db, job, {"delivered": 12})
    worker._fail_job(db, job, "Upstream timeout")
    billing_router._notify_subscription_activated(db, org.id, owner.email, pro)
    payments_service._handle_failed(
        db,
        {"payload": {"payment": {"entity": {"order_id": payment.provider_order_id, "error_description": "Bank declined"}}}},
        f"evt_fail_{uuid.uuid4().hex[:6]}",
    )

    subjects = "\n".join(m["subject"] for m in sent)
    assert "lead list is ready" in subjects
    assert "search could not finish" in subjects
    assert "plan is active" in subjects
    assert "Payment could not be completed" in subjects


def test_member_lead_search_a_to_z_flow(db, monkeypatch):
    monkeypatch.setattr("app.worker.poll_once", lambda: None)
    member, org, membership = _setup_workspace(
        db, user_role=Role.team_member, org_role=OrgRole.member
    )
    seed_search = Search(org_id=org.id, user_id=member.id, query="Seeded Mumbai fintech")
    other_search = Search(org_id=org.id, user_id=member.id, query="Other Delhi SaaS")
    db.add_all([seed_search, other_search])
    db.flush()
    done_job = Job(
        org_id=org.id,
        search_id=seed_search.id,
        type="search",
        status=JobStatus.done,
        result_summary={"target_count": 5, "collected": 4, "deduplicated": 2, "delivered": 1, "credits_used": 1},
    )
    db.add(done_job)
    lead_a = Lead(
        org_id=org.id, search_id=seed_search.id, name="Karan Rao", title="Founder",
        company="PayPulse", email="karan@paypulse.test", score=88, tier="hot", source="serper", status="new",
    )
    lead_b = Lead(
        org_id=org.id, search_id=other_search.id, name="Neha Jain", title="CTO",
        company="CloudDesk", email="neha@clouddesk.test", score=72, tier="warm", source="apollo", status="new",
    )
    db.add_all([lead_a, lead_b])
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_user] = lambda: member
    app.dependency_overrides[current_membership] = lambda: membership
    app.dependency_overrides[current_org_id] = lambda: org.id
    try:
        with TestClient(app) as client:
            page = client.get("/searches")
            assert page.status_code == 200
            assert "Guided ICP Filters" in page.text
            assert "All team" in page.text and "My searches" in page.text

            filtered = client.get("/searches?q=Mumbai&scope=mine&status=done")
            assert filtered.status_code == 200
            assert "Seeded Mumbai fintech" in filtered.text
            assert "Other Delhi SaaS" not in filtered.text

            # Submit using guided filters without manual textarea text
            created = client.post(
                "/searches",
                data={
                    "query": "",
                    "role": "CTO",
                    "location": "Pune",
                    "industry": "Fintech",
                    "company_size": "11-50",
                    "target_count": "5",
                },
                follow_redirects=False,
            )
            assert created.status_code == 303
            job_loc = created.headers["location"]
            assert job_loc.startswith("/jobs/")

            job_view = client.get(job_loc)
            assert job_view.status_code == 200
            assert "CTO in Fintech companies (11-50 employees) located in Pune" in job_view.text

            cancel_resp = client.post(f"{job_loc}/cancel", follow_redirects=False)
            assert cancel_resp.status_code == 303

            # Inspect completed job status preview + scoped /leads + CSV export
            done_status = client.get(f"/jobs/{done_job.id}/status")
            assert done_status.status_code == 200
            assert "Leads delivered" in done_status.text
            assert "Karan Rao" in done_status.text

            scoped_leads = client.get(f"/leads?search_id={seed_search.id}")
            assert scoped_leads.status_code == 200
            assert "Karan Rao" in scoped_leads.text
            assert "Neha Jain" not in scoped_leads.text

            csv_resp = client.get(f"/leads/export?fmt=csv&search_id={seed_search.id}")
            assert csv_resp.status_code == 200
            assert "karan@paypulse.test" in csv_resp.text
            assert "neha@clouddesk.test" not in csv_resp.text

            rerun = client.post(f"/searches/{seed_search.id}/rerun", data={"target_count": "5"}, follow_redirects=False)
            assert rerun.status_code == 303
            assert rerun.headers["location"].startswith("/jobs/")
    finally:
        app.dependency_overrides.clear()


def test_admin_lead_search_and_job_inspector_a_to_z(db, monkeypatch):
    monkeypatch.setattr("app.worker.poll_once", lambda: None)
    admin_user, org, _ = _setup_workspace(
        db, user_role=Role.system_owner, org_role=OrgRole.owner
    )
    seed_search = Search(org_id=org.id, user_id=admin_user.id, query="Enterprise FinOps buyers")
    db.add(seed_search)
    db.flush()
    done_job = Job(
        org_id=org.id,
        search_id=seed_search.id,
        type="admin_test",
        status=JobStatus.done,
        result_summary={"target_count": 5, "collected": 3, "deduplicated": 2, "delivered": 1, "credits_used": 0, "admin_test": True},
    )
    db.add(done_job)
    lead = Lead(
        org_id=org.id, search_id=seed_search.id, name="Vikram Seth", title="VP Finance",
        company="FinScale", email="vikram@finscale.test", score=92, tier="hot", source="tavily", status="new",
    )
    db.add(lead)
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_admin] = lambda: admin_user
    try:
        with TestClient(app) as client:
            ls_page = client.get("/admin/lead-search")
            assert ls_page.status_code == 200
            assert "PLATFORM SEARCH CONSOLE" in ls_page.text
            assert "Vikram Seth" in ls_page.text
            assert "/admin/lead-search" in ls_page.text

            filtered_ls = client.get(f"/admin/lead-search?q=FinScale&org_id={org.id}&tier=hot")
            assert filtered_ls.status_code == 200
            assert "Vikram Seth" in filtered_ls.text

            run_resp = client.post(
                "/admin/lead-search/run",
                data={
                    "org_id": str(org.id),
                    "role": "Head of Growth",
                    "location": "Bengaluru",
                    "industry": "SaaS",
                    "target_count": "10",
                    "admin_test": "on",
                },
                follow_redirects=False,
            )
            assert run_resp.status_code == 303
            admin_job_loc = run_resp.headers["location"]
            assert admin_job_loc.startswith("/admin/jobs/")

            detail = client.get(admin_job_loc)
            assert detail.status_code == 200
            assert "ADMIN TEST RUN" in detail.text

            done_detail = client.get(f"/admin/jobs/{done_job.id}/status")
            assert done_detail.status_code == 200
            assert "Vikram Seth" in done_detail.text

            jobs_search = client.get(f"/admin/jobs?q=FinOps&org_id={org.id}")
            assert jobs_search.status_code == 200
            assert f"#{done_job.id}" in jobs_search.text

            exp = client.get("/admin/lead-search/export?fmt=csv&q=FinScale")
            assert exp.status_code == 200
            assert "vikram@finscale.test" in exp.text
    finally:
        app.dependency_overrides.clear()


def test_worker_admin_test_flag_no_longer_bypasses_billing(db, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    from app import worker
    from app.services.wallet import get_credits

    admin_user, org, _ = _setup_workspace(
        db, user_role=Role.system_owner, org_role=OrgRole.owner
    )
    # Give the workspace credits: the legacy admin_test flag must not grant a
    # free pass over the normal reserve/refund accounting.
    db.add(CreditLedger(org_id=org.id, delta=10, reason="topup"))
    search = Search(org_id=org.id, user_id=admin_user.id, query="Admin test fintech")
    db.add(search)
    db.flush()
    job = Job(
        org_id=org.id,
        search_id=search.id,
        type="admin_test",
        status=JobStatus.running,
        result_summary={"target_count": 3, "admin_test": True},
    )
    db.add(job)
    db.commit()
    starting_credits = get_credits(org.id, db)

    async def fake_execute(
        org_id, search, plan_features, target, providers=None, llm_provider=None, db=None,
        **kwargs,
    ):
        from app.services import quota
        state = kwargs.get("state")
        if isinstance(state, dict):
            state["reserved"] = 1
        quota.reserve_credits(
            org_id, 1, f"job {plan_features.get('job_id')}", db,
            job_id=plan_features.get("job_id"),
        )
        return (
            [{
                "name": "Meera Nair",
                "title": "CEO",
                "company": "FinNova",
                "domain": "finnova.test",
                "email": "meera@finnova.test",
                "source": "public",
                "score": 85,
                "tier": "hot",
            }],
            {"target_count": target, "collected": 1, "deduplicated": 1},
        )

    monkeypatch.setattr(worker, "SessionLocal", sessionmaker(bind=db.get_bind(), autoflush=False, autocommit=False, future=True))
    monkeypatch.setattr("app.services.email.send_email", lambda *a, **kw: True)
    monkeypatch.setattr(worker, "_execute_job", fake_execute)
    worker.process_job(job.id)

    db.expire_all()
    refreshed = db.get(Job, job.id)
    assert refreshed.status == JobStatus.done
    assert refreshed.result_summary["delivered"] == 1
    # Phase 2 reserves only delivered leads: 1 reserved, 1 delivered, no refund.
    assert refreshed.result_summary["credits_used"] == 1
    assert get_credits(org.id, db) == starting_credits - 1
    # Legacy flag no longer survives into the final billing summary.
    assert not refreshed.result_summary.get("admin_test")


def test_single_row_bulk_actions_ai_engine_and_docs_integrity():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    css = (root / "app" / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    assert ".lf-select-wrap-inline" in css
    assert "flex: 0 0 auto;" in css

    leads_tpl = (root / "app" / "templates" / "leads.html").read_text(encoding="utf-8")
    assert 'flex-wrap:nowrap;' in leads_tpl

    ai_tpl = (root / "app" / "templates" / "admin" / "ai_providers.html").read_text(encoding="utf-8")
    assert 'class="lf-btn lf-secondary" id="lf-ai-models-button"' in ai_tpl
    assert 'formaction="/admin/ai-providers/{{ provider.id }}/test" class="lf-btn lf-secondary"' in ai_tpl

    base_tpl = (root / "app" / "templates" / "base.html").read_text(encoding="utf-8")
    assert "htmx:afterSwap" in base_tpl

    reqs = (root / "requirements.txt").read_text(encoding="utf-8")
    assert "requests==" in reqs and "fastapi==" in reqs

    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "docs/screenshots/01-landing.png" in readme
    assert "docs/screenshots/04-leads-workspace.png" in readme
    assert "docs/screenshots/08-admin-ai-engine.png" in readme
    for rel_img in (
        "01-landing.png",
        "02-member-dashboard.png",
        "03-lead-search-studio.png",
        "04-leads-workspace.png",
        "05-admin-overview.png",
        "06-admin-lead-search.png",
        "07-admin-lead-sources.png",
        "08-admin-ai-engine.png",
        "09-admin-payments.png",
        "10-admin-notifications.png",
        "11-blog-studio.png",
        "12-owner-billing.png",
    ):
        assert (root / "docs" / "screenshots" / rel_img).exists()


def test_no_gateway_setup_leak_and_eye_hover_everywhere(db):
    from pathlib import Path
    from app.models import AuditLog, ProviderConfig
    from app.services.crypto import encrypt_secret
    from app.services.provider_vault import ensure_provider_defaults

    root = Path(__file__).resolve().parents[1]
    base_html = (root / "app" / "templates" / "base.html").read_text(encoding="utf-8")
    assert "lfWrapPasswords" in base_html
    assert "lf-pw-eye" in base_html
    assert "mouseenter" in base_html and "mouseleave" in base_html

    portal_tpl = (root / "app" / "templates" / "portal.html").read_text(encoding="utf-8")
    checkout_tpl = (root / "app" / "templates" / "checkout.html").read_text(encoding="utf-8")
    assert "Online payments are not configured yet" not in portal_tpl
    assert "Gateway Setup" not in portal_tpl
    assert "Gateway setup required" not in portal_tpl
    assert "Gateway Setup" not in checkout_tpl

    owner, org, membership = _setup_workspace(
        db, user_role=Role.tenant_owner, org_role=OrgRole.owner
    )
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_user] = lambda: owner
    app.dependency_overrides[current_membership] = lambda: membership
    app.dependency_overrides[current_org_id] = lambda: org.id
    try:
        with TestClient(app) as client:
            portal = client.get("/billing/portal")
            assert portal.status_code == 200
            assert "Online payments are not configured yet" not in portal.text
            assert "Gateway Setup" not in portal.text
            assert "Gateway setup required" not in portal.text
    finally:
        app.dependency_overrides.clear()

    admin_user, _, _ = _setup_workspace(
        db, user_role=Role.system_owner, org_role=OrgRole.owner
    )
    ensure_provider_defaults(db)
    smtp = db.query(ProviderConfig).filter(ProviderConfig.key == "smtp").first()
    smtp.secret_ciphertext = encrypt_secret("smtp-secret-9988")
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_admin] = lambda: admin_user
    try:
        with TestClient(app) as client:
            notif = client.get("/admin/notifications")
            assert notif.status_code == 200
            assert "smtp-secret-9988" not in notif.text
            assert 'data-reveal-url="/admin/notifications/smtp/reveal"' in notif.text
            assert "lf-smtp-reveal" not in notif.text

            ai_page = client.get("/admin/ai-providers")
            assert ai_page.status_code == 200
            assert "Reveal key" not in ai_page.text
            assert "lf-ai-reveal" not in ai_page.text

            rev = client.post("/admin/notifications/smtp/reveal")
            assert rev.status_code == 200
            assert rev.json()["secret"] == "smtp-secret-9988"
            audit_row = db.query(AuditLog).filter(AuditLog.action == "reveal_smtp").first()
            assert audit_row is not None
    finally:
        app.dependency_overrides.clear()
