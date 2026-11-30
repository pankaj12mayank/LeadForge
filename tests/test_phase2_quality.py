from __future__ import annotations

import asyncio
import uuid

from sqlalchemy.orm import sessionmaker

from app import worker
from app.models import (
    CostEvent, Job, JobStatus, Lead, LeadProvenance, LeadVerification,
    Membership, OrgRole, Organization, Plan, Role, Search, Subscription, SubStatus, User,
)
from app.schemas.lead_plan import LeadPlan
from app.services import cost, enrich, identity, planner, query_normalize, quota, score, suppression
from app.services.domain_cache import DomainCache
from app.services.http import gather_limited
from app.services.provider_vault import ProviderSnapshot
from app.services.sources import get_sources
from app.services.sources.registry import policy_for
from app.services.llm import LLMResult


def _setup(db, credits=20):
    user = User(email=f"p2-{uuid.uuid4().hex}@x.test", password_hash="x", name="Owner")
    db.add(user)
    db.flush()
    org = Organization(name="Phase 2 Org", owner_id=user.id)
    db.add(org)
    db.flush()
    db.add(Membership(user_id=user.id, org_id=org.id, role=OrgRole.owner))
    plan = db.query(Plan).filter(Plan.code == "growth").first()
    if plan is None:
        plan = Plan(
            code="growth", name="Growth", price_inr=0, monthly_credits=100,
            seats=5, features={"scoring": "full", "sources": ["apollo", "websearch"]},
        )
        db.add(plan)
        db.flush()
    db.add(Subscription(org_id=org.id, plan_id=plan.id, status=SubStatus.active))
    quota.add_credits(org.id, credits, "test topup", db)
    search = Search(org_id=org.id, user_id=user.id, query="Fintech founders in India")
    db.add(search)
    db.flush()
    job = Job(
        org_id=org.id, search_id=search.id, status=JobStatus.queued,
        result_summary={"target_count": 2},
    )
    db.add(job)
    db.commit()
    return user, org, search, job


def test_synthetic_identity_keeps_keyless_leads():
    first = {"name": "Rhea Sen", "company": "Acme", "location": "Pune"}
    second = dict(first)
    third = {"name": "Another Person", "company": "Beta"}
    assert identity.identity_value(first) == identity.identity_value(second)
    assert identity.identity_value(first) != identity.identity_value(third)
    assert identity.identity_value(first).startswith("synthetic|")


def test_suppression_and_org_merge_happen_before_reservation(db, monkeypatch):
    user, org, search, job = _setup(db)
    db.add(Lead(org_id=org.id, email="existing@example.com", name="Existing"))
    db.commit()

    async def fake_plan(query, *, features=None, db=None):
        return LeadPlan(
            sources=["public_directory"], filters={"keywords": ["fintech"], "locations": ["India"]},
            region="india",
        )

    async def fake_sources(org_id, features, plan, limit, providers=None, **kwargs):
        return [
            {"name": "Existing", "email": "existing@example.com", "source": "public"},
            {"name": "Blocked", "email": "blocked@example.com", "source": "public"},
            {"name": "Rhea Sen", "email": "rhea@example.com", "source": "public"},
        ]

    async def fake_enrich(leads, keys, **kwargs):
        out = []
        for lead in leads:
            item = dict(lead)
            item["_enrichment_cost_usd"] = 0.01
            out.append(item)
        return out

    async def fake_score(leads, **kwargs):
        return [dict(lead, score=80, tier="hot") for lead in leads]

    db.add(suppression.SuppressionList(
        org_id=org.id, kind="email", normalized_value="blocked@example.com", reason="opt-out"
    ))
    db.commit()
    monkeypatch.setattr(planner, "plan_query", fake_plan)
    monkeypatch.setattr(worker, "_run_sources", fake_sources)
    monkeypatch.setattr(enrich, "enrich_batch", fake_enrich)
    monkeypatch.setattr(score, "score_leads", fake_score)

    state = {}
    delivered, summary = asyncio.run(worker._execute_job(
        org.id, search, {"sources": ["public_directory"]}, 2, {}, None, db,
        job_id=job.id, state=state, client=object(),
    ))
    assert [lead["name"] for lead in delivered] == ["Rhea Sen"]
    assert summary["suppressed"] == 1
    assert summary["reserved"] == 1
    assert state["reserved"] == 1
    assert quota.get_credits(org.id, db) == 19
    assert db.query(CostEvent).filter(CostEvent.job_id == job.id).count() >= 1


def test_bounded_concurrency_and_domain_cache():
    active = 0
    peak = 0

    async def handler(item):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        return item * 2

    results = asyncio.run(gather_limited(list(range(10)), handler, limit=2))
    assert results == [i * 2 for i in range(10)]
    assert peak <= 2

    calls = []

    async def producer():
        calls.append(1)
        return "cached"

    async def run():
        cache = DomainCache(ttl_seconds=60)
        first = await cache.get_or_set("domain:acme.test", producer)
        second = await cache.get_or_set("domain:acme.test", producer)
        return first, second

    assert asyncio.run(run()) == ("cached", "cached")
    assert len(calls) == 1


def test_source_registry_filters_and_region_routes():
    custom = ProviderSnapshot(
        key="custom_denied", name="Denied", kind="source", enabled=True,
        base_url="https://example.com/leads", api_key="tok", config={"commercial_use_ok": False},
    )
    allowed = ProviderSnapshot(
        key="custom_ok", name="Allowed", kind="source", enabled=True,
        base_url="https://example.com/leads", api_key="tok", config={"commercial_use_ok": True},
    )
    names = {s.name for s in get_sources(
        {"sources": ["apollo", "websearch"]},
        {"custom_denied": custom, "custom_ok": allowed},
        region="india",
    )}
    assert "custom_denied" not in names
    assert "custom_ok" in names
    assert "public_directory" in names
    assert policy_for("custom_denied", custom).commercial_use_ok is False


def test_query_normalization_and_planner_region(db):
    normalized = query_normalize.normalize_query("Find fintech startups in India")
    assert normalized["region"] == "india"
    assert "fintech" in normalized["keywords"]

    plan = asyncio.run(planner.plan_query("India fintech founders", db=db))
    assert plan.region == "india"
    assert "fintech" in (plan.normalized_query or "")
    assert plan.filters["keywords"]


def test_planner_records_llm_cost(db):
    user, org, _, job = _setup(db, credits=0)

    async def fake_call(system, user, schema, **kwargs):
        return LLMResult(
            schema(sources=["websearch"], filters={"keywords": ["x"]}),
            "{}", "test-ai", tokens=100, cost_usd=0.25,
        )

    import app.services.planner as planner_module
    original = planner_module.call_json_with_failover
    planner_module.call_json_with_failover = fake_call
    try:
        asyncio.run(planner.plan_query(
            "x", features={"org_id": org.id, "job_id": job.id, "sources": ["websearch"]}, db=db
        ))
    finally:
        planner_module.call_json_with_failover = original

    event = db.query(CostEvent).filter(CostEvent.operation == "plan_query").first()
    assert event is not None
    assert event.cost_usd == 0.25
    assert event.org_id == org.id and event.job_id == job.id


def test_process_job_persists_provenance_and_verification(db, monkeypatch):
    user, org, _, job = _setup(db)

    async def fake_execute(org_id, search, plan_features, target, providers=None, llm_provider=None, db=None, **kwargs):
        state = kwargs.get("state") or {}
        state["reserved"] = 2
        quota.reserve_credits(
            org_id, 2, f"job {plan_features.get('job_id')}", db, job_id=plan_features.get("job_id")
        )
        return (
            [
                {
                    "name": "Rhea Sen", "email": "rhea@example.com", "domain": "acme.test",
                    "source": "public", "identity_key": identity.identity_value({"email": "rhea@example.com"}),
                },
                {"name": "No Key Lead", "company": "Beta", "source": "public"},
            ],
            {"target_count": target, "collected": 2, "deduplicated": 2, "reserved": 2},
        )

    monkeypatch.setattr(worker.SessionLocal, "configure", lambda **kwargs: None) if False else None
    monkeypatch.setattr(worker, "SessionLocal", sessionmaker(
        bind=db.get_bind(), autoflush=False, autocommit=False, future=True,
    ))
    monkeypatch.setattr("app.services.email.send_email", lambda *a, **kw: True)
    monkeypatch.setattr(worker, "_execute_job", fake_execute)

    worker.process_job(job.id)
    db.expire_all()
    updated = db.get(Job, job.id)
    assert updated.status == JobStatus.done
    assert updated.duration_ms is not None
    assert updated.result_summary["delivered"] == 2
    assert updated.result_summary["provenance_count"] == 2
    assert db.query(Lead).filter(Lead.org_id == org.id).count() == 2
    asserts = db.query(LeadProvenance).filter(LeadProvenance.org_id == org.id).count()
    assert asserts == 2
    assert db.query(LeadVerification).count() == 8
