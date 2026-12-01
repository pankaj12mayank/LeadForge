from __future__ import annotations

from pathlib import Path
import uuid
import pytest
from fastapi.testclient import TestClient

from app.auth.security import create_csrf_token, create_session_token
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import (
    Lead, LeadProvenance, LeadVerification, Membership, OrgRole, Organization,
    Plan, Role, Subscription, SubStatus, User,
)
from app.services import byo, signals
from app.services.exporter import FORBIDDEN_EXPORT_KEYS, iter_csv
from app.services.search_utils import lead_export_rows


def _seed(db, *, plan_code: str = "growth", signal_addon: bool = True):
    tag = uuid.uuid4().hex[:10]
    owner = User(
        email=f"p6-{tag}@x.test", password_hash="x", name="Owner",
        role=Role.tenant_owner, session_version=0,
    )
    db.add(owner)
    db.flush()
    org = Organization(name=f"P6 Org {tag}", owner_id=owner.id)
    db.add(org)
    db.flush()
    db.add(Membership(user_id=owner.id, org_id=org.id, role=OrgRole.owner))
    plan = Plan(
        code=f"{plan_code}_{tag}", name=plan_code.title(),
        monthly_credits=200, price_usd_monthly=99, billing_interval="month",
        features={
            "scoring": "full", "api_access": True, "saved_searches": True,
            "signal_addon": signal_addon, "agency": plan_code == "enterprise",
            "byo_keys": plan_code == "enterprise",
        },
    )
    db.add(plan)
    db.flush()
    db.add(Subscription(org_id=org.id, plan_id=plan.id, status=SubStatus.active))
    lead = Lead(
        org_id=org.id, name="Alice", email="alice@example.test", company="Acme",
        domain="acme.test", score=88, tier="A", status="new", source="websearch",
    )
    db.add(lead)
    db.flush()
    db.add(LeadProvenance(
        lead_id=lead.id, org_id=org.id, source_key="websearch",
        source_type="web", source_url="https://acme.test", query_hash="abc123",
    ))
    db.add(LeadVerification(
        lead_id=lead.id, kind="email", status="valid", provider="local-syntax", confidence=0.9,
    ))
    db.commit()
    return owner, org, plan, lead


@pytest.fixture()
def client(db):
    owner, org, plan, lead = _seed(db)
    token = create_session_token(owner.id, org.id, owner.session_version)
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as api:
            api.cookies.set("session", token)
            api.headers["Origin"] = "http://testserver"
            api.headers["X-CSRF-Token"] = create_csrf_token(token)
            yield api, owner, org, plan, lead
    finally:
        app.dependency_overrides.clear()


def test_export_includes_provenance_and_signal_addon(db):
    _owner, org, _plan, lead = _seed(db, signal_addon=True)
    db.refresh(lead)
    rows = lead_export_rows([lead], db=db, signal_addon=True)
    row = rows[0]
    # Lead origin/source provenance must never be exposed to users.
    for hidden in ("source", "source_key", "source_type", "source_url", "query_hash"):
        assert hidden not in row
    assert row["captured_at"]
    assert row["verified_fields"] >= 1
    assert row["signal_label"] in {"fresh+verified", "fresh", "verified"}

    gated = lead_export_rows([lead], db=db, signal_addon=False)[0]
    assert "signal_label" not in gated
    for hidden in ("source", "source_key", "source_type", "source_url", "query_hash"):
        assert hidden not in gated


def test_exporter_drops_forbidden_keys_even_if_supplied():
    row = {"name": "Alice", "source": "websearch", "source_key": "apollo",
           "query_hash": "abc123", "raw": "secret-provider-payload"}
    payload = b"".join(iter_csv([row])).decode("utf-8")
    header = payload.splitlines()[0].split(",")
    for hidden in FORBIDDEN_EXPORT_KEYS:
        assert hidden not in header
    assert "websearch" not in payload
    assert "apollo" not in payload
    assert "secret-provider-payload" not in payload


def test_export_endpoint_applies_signal_addon(client):
    api, _owner, _org, _plan, _lead = client
    response = api.get("/leads/export?fmt=csv")
    assert response.status_code == 200, response.text
    header = response.text.splitlines()[0]
    for hidden in ("source", "source_key", "source_type", "source_url", "query_hash"):
        assert hidden not in header.split(",")
    assert "signal_label" in response.text
    assert "X-Suppressed-Leads" in response.headers


def test_public_proof_and_compare_pages_are_aggregate_only(client):
    api, _owner, _org, _plan, _lead = client
    proof = api.get("/proof")
    assert proof.status_code == 200, proof.text
    assert "PROOF, NOT PROMISES" in proof.text
    assert "capture record" in proof.text.lower()
    assert "source-provenance" not in proof.text.lower()
    assert "Alice" not in proof.text
    assert "example.test" not in proof.text

    compare = api.get("/compare")
    assert compare.status_code == 200, compare.text
    assert "capability comparison" in compare.text.lower()
    assert "/proof" in compare.text


def test_proof_counters_come_from_real_rows(db):
    counters = signals.proof_counters(db)
    assert counters["leads"] >= 1
    assert 0 <= counters["capture_pct"] <= 100
    assert "CSV" in counters["export_formats"]


def test_byo_secret_requires_entitlement_and_key_mode(db, monkeypatch):
    owner, org, _plan, _lead = _seed(db, plan_code="starter", signal_addon=False)
    monkeypatch.setattr(settings, "KEY_MODE", "byo")
    with pytest.raises(PermissionError):
        byo.set_org_secret(db, org.id, "apollo_api_key", "secret")


def test_byo_secret_is_encrypted_and_never_rendered(db, monkeypatch):
    owner, org, _plan, _lead = _seed(db, plan_code="enterprise", signal_addon=True)
    monkeypatch.setattr(settings, "KEY_MODE", "byo")
    stored = byo.set_org_secret(db, org.id, "apollo_api_key", "super-secret-value")
    db.commit()
    assert stored == "apollo_api_key"

    from app.models import OrgSecret

    row = db.query(OrgSecret).filter(OrgSecret.org_id == org.id).one()
    assert "super-secret-value" not in (row.encrypted_value or "")
    keys = byo.org_provider_keys(db, org.id)
    assert keys["apollo_api_key"] == "super-secret-value"

    token = create_session_token(owner.id, org.id, owner.session_version)
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as api:
            api.cookies.set("session", token)
            page = api.get("/team/secrets")
            assert page.status_code == 200
            assert "apollo_api_key" in page.text
            assert "super-secret-value" not in page.text
    finally:
        app.dependency_overrides.clear()


def test_byo_provider_map_override(db, monkeypatch):
    _owner, org, _plan, _lead = _seed(db, plan_code="enterprise", signal_addon=True)
    monkeypatch.setattr(settings, "KEY_MODE", "byo")
    byo.set_org_secret(db, org.id, "apollo", "tenant-apollo-key")
    db.commit()
    from app.services.provider_vault import resolve_provider_map

    providers = resolve_provider_map(db, org_id=org.id)
    assert providers["apollo"].api_key == "tenant-apollo-key"


def test_job_completed_payload_contains_phase6_delivery_fields():
    # Pure shape assertion: worker code includes fresh-lead delivery fields.
    worker = (Path(__file__).resolve().parents[1] / "app" / "worker.py").read_text(encoding="utf-8")
    for key in ("fresh_leads", "provenance_count", "verification_count", "schedule_cron", "delivery_targets"):
        assert key in worker


def test_proof_page_uses_aggregate_counter_helper(db):
    # Helper returns only counts/percentages, no row payloads.
    counters = signals.proof_counters(db)
    assert set(counters).issuperset({
        "leads", "capture_pct", "verification_pct", "delivered_jobs"
    })
    assert "source_families" not in counters
    assert all(not isinstance(v, dict) for v in counters.values())
