from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.auth.api_key import hash_api_key
from app.auth.deps import current_membership, current_org_id, require_tenant_owner, require_user
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import (
    ApiKey, Job, JobStatus, Lead, Membership, OrgRole, Organization, Plan, RateLimitEvent,
    Role, Search, Subscription, SubStatus, User, WebhookDelivery,
)
from app.services import crm, exporter, quota, webhooks


def _seed(db, *, api_access: bool = True, credits: int = 80):
    tag = uuid.uuid4().hex[:10]
    owner = User(email=f"p3-{tag}@x.test", password_hash="x", name="Owner", role=Role.system_owner)
    db.add(owner)
    db.flush()
    org = Organization(name=f"P3 Org {tag}", owner_id=owner.id)
    db.add(org)
    db.flush()
    db.add(Membership(user_id=owner.id, org_id=org.id, role=OrgRole.owner))

    plan = Plan(
        code=f"p3-{tag}", name="P3 Growth", price_inr=0, monthly_credits=100, seats=5,
        features={"api_access": api_access, "scoring": "full"},
    )
    db.add(plan)
    db.flush()
    db.add(Subscription(org_id=org.id, plan_id=plan.id, status=SubStatus.active))
    quota.add_credits(org.id, credits, "phase3 test topup", db)

    raw_key = "lfk_" + uuid.uuid4().hex
    db.add(ApiKey(
        org_id=org.id,
        key_hash=hash_api_key(raw_key),
        name="CI",
        prefix=raw_key[:8],
        created_by=owner.id,
    ))

    other_owner = User(email=f"p3-other-{tag}@x.test", password_hash="x", name="Other", role=Role.system_owner)
    db.add(other_owner)
    db.flush()
    other_org = Organization(name=f"P3 Other {tag}", owner_id=other_owner.id)
    db.add(other_org)
    db.flush()

    mine = f"mine-{tag}@x.test"
    theirs = f"theirs-{tag}@x.test"
    db.add(Lead(org_id=org.id, name="Mine", email=mine, company="MineCo", score=50, status="new"))
    db.add(Lead(org_id=other_org.id, name="Theirs", email=theirs, company="OtherCo", score=70, status="new"))
    db.commit()
    return SimpleNamespace(
        owner=owner, org=org, other_org=other_org, raw_key=raw_key,
        tag=tag, mine=mine, theirs=theirs,
    )


@pytest.fixture()
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def _headers(seed) -> dict[str, str]:
    return {"X-API-Key": seed.raw_key}


def test_api_key_cannot_cross_org_and_revoked_key_fails(client, db):
    seed = _seed(db)
    response = client.get("/api/v1/leads", headers=_headers(seed))
    assert response.status_code == 200, response.text
    emails = [item["email"] for item in response.json()["leads"]]
    assert seed.mine in emails
    assert seed.theirs not in emails

    stored = db.query(ApiKey).filter(ApiKey.key_hash == hash_api_key(seed.raw_key)).one()
    assert stored.last_used_at is not None
    stored.revoked_at = datetime.now(timezone.utc)
    db.commit()
    assert client.get("/api/v1/leads", headers=_headers(seed)).status_code == 401


def test_api_access_feature_gates_key(client, db):
    seed = _seed(db, api_access=False)
    assert client.get("/api/v1/leads", headers=_headers(seed)).status_code == 403


def test_api_search_creates_real_search_and_job(client, db):
    seed = _seed(db)
    response = client.post(
        "/api/v1/searches",
        headers=_headers(seed),
        json={"query": "CFOs in London", "target_count": 3},
    )
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["status"] == "queued"
    assert data["target_count"] == 3
    assert data["org_id"] == seed.org.id

    search = db.get(Search, data["search_id"])
    job = db.get(Job, data["job_id"])
    assert search.org_id == seed.org.id
    assert search.user_id == seed.owner.id
    assert job.org_id == seed.org.id
    assert job.status == JobStatus.queued
    assert job.result_summary["target_count"] == 3
    assert job.result_summary["query"] == data["query"]


def test_rate_limit_returns_json_429_with_retry_after(client, db):
    seed = _seed(db)
    key = f"jobs:org:{seed.org.id}"
    for _ in range(settings.RATE_LIMIT_JOBS_PER_HOUR):
        db.add(RateLimitEvent(key=key, created_at=datetime.now(timezone.utc)))
    db.commit()

    response = client.post("/api/v1/searches", headers=_headers(seed), json={"query": "blocked"})
    assert response.status_code == 429, response.text
    assert response.json()["detail"] == "Job rate limit exceeded"
    assert int(response.headers["Retry-After"]) >= 1


def test_openapi_contract_declares_api_key_and_429(client, db):
    _seed(db)
    spec = client.get("/openapi.json").json()
    scheme = spec["components"]["securitySchemes"]["ApiKeyAuth"]
    assert scheme == {"type": "apiKey", "in": "header", "name": "X-API-Key"}
    operation = spec["paths"]["/api/v1/searches"]["post"]
    assert operation["security"] == [{"ApiKeyAuth": []}]
    for code in ("401", "402", "403", "422", "429"):
        assert code in operation["responses"]
    assert "Retry-After" in operation["responses"]["429"]["headers"]
    properties = spec["components"]["schemas"]["SearchCreateRequest"]["properties"]
    assert "target_count" in properties and "query" in properties


def test_api_validation_error_is_json(client, db):
    seed = _seed(db)
    response = client.post(
        "/api/v1/searches", headers=_headers(seed), json={"target_count": 999}
    )
    assert response.status_code == 422
    assert isinstance(response.json(), dict)


def test_webhook_delivery_is_replay_safe_and_signed(client, db):
    seed = _seed(db)
    endpoint, secret = webhooks.create_endpoint(
        db, seed.org.id, "ops", "https://example.test/hook", ["job.completed"], "s3cret"
    )
    db.commit()
    assert endpoint.org_id == seed.org.id
    assert secret == "s3cret"

    event_id = "job.completed:fixed-11"
    assert webhooks.enqueue_event(
        db, seed.org.id, "job.completed", {"job_id": 11}, event_id=event_id
    ) == 1
    assert webhooks.enqueue_event(
        db, seed.org.id, "job.completed", {"job_id": 11}, event_id=event_id
    ) == 0
    db.commit()
    assert db.query(WebhookDelivery).filter(WebhookDelivery.org_id == seed.org.id).count() == 1

    class FakeClient:
        def __init__(self):
            self.calls = []

        async def post(self, url, content=None, headers=None, **kwargs):
            self.calls.append((url, content, headers))
            return SimpleNamespace(status_code=200)

        async def aclose(self):
            return None

    fake = FakeClient()
    delivered = asyncio.run(webhooks.deliver_pending(db, client=fake))
    assert len(delivered) == 1
    assert delivered[0].status == "delivered"
    assert delivered[0].attempts == 1
    url, body, headers = fake.calls[0]
    assert url == "https://example.test/hook"
    assert headers["X-LeadForge-Event-Id"] == event_id
    assert headers["X-LeadForge-Signature"] == webhooks.sign_payload("s3cret", body)
    assert asyncio.run(webhooks.deliver_pending(db, client=FakeClient())) == []


def test_crm_adapters_dispatch_structured_results(client, db):
    _seed(db)

    class FakeClient:
        def __init__(self):
            self.calls = []

        async def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return SimpleNamespace(status_code=201)

        async def aclose(self):
            return None

    fake = FakeClient()
    lead = {"name": "Ada Lovelace", "email": "ada@x.test", "company": "Analytical", "score": 90}
    result = asyncio.run(crm.push_to_crm(
        "hubspot", "https://crm.test", "tok", [lead], client=fake
    ))
    assert result.ok and result.status_code == 201
    url, kwargs = fake.calls[0]
    assert url.endswith("/crm/v3/objects/contacts/batch/upsert")
    assert kwargs["json"]["inputs"][0]["properties"]["firstname"] == "Ada"
    assert "hubspot" in crm.SUPPORTED_PROVIDERS

    unsupported = asyncio.run(crm.push_to_crm("unknown", "", None, [lead], client=fake))
    assert not unsupported.ok
    assert "unsupported" in unsupported.error


def test_export_streams_and_sanitizes_formulas(client, db):
    seed = _seed(db)
    assert exporter.sanitize_value("=SUM(1+1)").startswith("'")
    assert exporter.sanitize_value("  =SUM(1+1)").startswith("'")
    assert exporter.sanitize_value("@cmd").startswith("'")
    assert exporter.sanitize_value("hello") == "hello"

    csv_bytes = b"".join(exporter.iter_csv([{"name": "  =SUM(1+1)", "email": "a@b.test"}]))
    assert b"'  =SUM(1+1)" in csv_bytes
    xlsx_bytes = b"".join(exporter.iter_xlsx([{"name": "=SUM(1+1)"}]))
    assert xlsx_bytes.startswith(b"PK")

    lead = db.query(Lead).filter(Lead.org_id == seed.org.id).first()
    lead.name = "=SUM(1+1)"
    db.commit()
    app.dependency_overrides[current_org_id] = lambda: seed.org.id
    response = client.get("/leads/export?fmt=csv")
    assert response.status_code == 200
    assert "'=SUM(1+1)" in response.text


def test_self_serve_api_key_lifecycle(client, db):
    seed = _seed(db)
    app.dependency_overrides[require_tenant_owner] = lambda: seed.owner
    app.dependency_overrides[current_org_id] = lambda: seed.org.id

    created = client.post("/team/api-keys", data={"name": "CI key"})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["key"].startswith("lfk_")
    assert body["prefix"] == body["key"][:8]
    assert any(item["id"] == body["id"] for item in client.get("/team/api-keys").json()["api_keys"])
    assert client.get("/api/v1/leads", headers={"X-API-Key": body["key"]}).status_code == 200

    rotated = client.post(f"/team/api-keys/{body['id']}/rotate")
    assert rotated.status_code == 200, rotated.text
    assert client.get("/api/v1/leads", headers={"X-API-Key": body["key"]}).status_code == 401
    new_key = rotated.json()["key"]
    assert client.get("/api/v1/leads", headers={"X-API-Key": new_key}).status_code == 200

    revoked = client.post(f"/team/api-keys/{rotated.json()['id']}/revoke")
    assert revoked.status_code == 200
    assert client.get("/api/v1/leads", headers={"X-API-Key": new_key}).status_code == 401


def test_api_key_delete_frees_slot_and_active_cap_enforced(client, db, monkeypatch):
    seed = _seed(db)
    app.dependency_overrides[require_tenant_owner] = lambda: seed.owner
    app.dependency_overrides[current_org_id] = lambda: seed.org.id

    # _seed already created one active key, so the cap of 2 allows exactly one more.
    monkeypatch.setattr(settings, "API_KEYS_MAX_ACTIVE", 2)

    first = client.post("/team/api-keys", data={"name": "cap one"})
    assert first.status_code == 201, first.text
    over = client.post("/team/api-keys", data={"name": "cap two"})
    assert over.status_code == 409, over.text
    assert "limit reached" in over.json()["detail"]

    # Removing a key frees a slot and kills it immediately.
    removed = client.post(f"/team/api-keys/{first.json()['id']}/delete")
    assert removed.status_code == 200, removed.text
    assert client.get(
        "/api/v1/leads", headers={"X-API-Key": first.json()["key"]}
    ).status_code == 401

    after = client.post("/team/api-keys", data={"name": "cap three"})
    assert after.status_code == 201, after.text

    # A deleted key id is gone for good.
    missing = client.post(f"/team/api-keys/{first.json()['id']}/delete")
    assert missing.status_code == 404


def test_integrations_page_renders_owner_api_key_flow(client, db):
    seed = _seed(db, api_access=True, credits=80)
    app.dependency_overrides[require_tenant_owner] = lambda: seed.owner
    app.dependency_overrides[current_org_id] = lambda: seed.org.id
    app.dependency_overrides[current_membership] = lambda: db.query(Membership).filter(
        Membership.user_id == seed.owner.id,
        Membership.org_id == seed.org.id,
    ).one()

    response = client.get("/integrations")
    assert response.status_code == 200, response.text
    assert "Create API key" in response.text
    assert "Workspace API keys" in response.text
    assert "X-API-Key" in response.text
    assert 'id="lf-create-api-key-form"' in response.text


def test_integrations_page_hides_key_flow_without_api_access(client, db):
    seed = _seed(db, api_access=False, credits=80)
    app.dependency_overrides[require_tenant_owner] = lambda: seed.owner
    app.dependency_overrides[current_org_id] = lambda: seed.org.id
    app.dependency_overrides[current_membership] = lambda: db.query(Membership).filter(
        Membership.user_id == seed.owner.id,
        Membership.org_id == seed.org.id,
    ).one()

    response = client.get("/integrations")
    assert response.status_code == 200, response.text
    assert "Upgrade to a plan that includes REST API access" in response.text
    assert 'id="lf-create-api-key-form"' not in response.text


def test_integrations_page_denies_team_member(client, db):
    seed = _seed(db, api_access=True, credits=80)
    tag = seed.tag
    member = User(
        email=f"p3-member-{tag}@x.test",
        password_hash="x",
        name="Member",
        role=Role.team_member,
        is_active=True,
    )
    db.add(member)
    db.flush()
    membership = Membership(user_id=member.id, org_id=seed.org.id, role=OrgRole.member)
    db.add(membership)
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_user] = lambda: member
    app.dependency_overrides[current_membership] = lambda: membership
    app.dependency_overrides[current_org_id] = lambda: seed.org.id
    app.dependency_overrides.pop(require_tenant_owner, None)

    response = client.get("/integrations", follow_redirects=False)
    assert response.status_code == 303
    assert (response.headers.get("location") or "").startswith("/")


def test_webhook_endpoint_rejects_unsafe_url(client, db):
    seed = _seed(db)
    app.dependency_overrides[require_tenant_owner] = lambda: seed.owner
    app.dependency_overrides[current_org_id] = lambda: seed.org.id
    response = client.post(
        "/team/webhooks", data={"name": "bad", "url": "http://127.0.0.1/hook"}
    )
    assert response.status_code == 422
