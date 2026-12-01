from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth.security import create_csrf_token, create_reset_token, create_session_token, read_reset_token, read_session_token
from app.config import Settings, settings
from app.db import get_db
from app.main import app
from app.models import (
    Lead, Membership, OrgRole, Organization, PrivacyRequest, PrivacyRequestType,
    Role, SuppressionList, User,
)
from app.services import privacy

ROOT = Path(__file__).resolve().parents[1]


def _seed(db):
    tag = uuid.uuid4().hex[:10]
    owner = User(
        email=f"p4-{tag}@x.test", password_hash="x", name="Owner",
        role=Role.tenant_owner, session_version=0,
    )
    db.add(owner)
    db.flush()
    org = Organization(name=f"P4 Org {tag}", owner_id=owner.id)
    db.add(org)
    db.flush()
    db.add(Membership(user_id=owner.id, org_id=org.id, role=OrgRole.owner))
    email = f"victim-{tag}@example.test"
    db.add(Lead(
        org_id=org.id, name="Victim", email=email, company="VictimCo",
        domain="example.test", score=50, status="new",
    ))
    db.commit()
    return owner, org, email


@pytest.fixture()
def client(db):
    owner, org, email = _seed(db)
    token = create_session_token(owner.id, org.id, owner.session_version)
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as test_client:
            test_client.cookies.set("session", token)
            test_client.headers["Origin"] = "http://testserver"
            test_client.headers["X-CSRF-Token"] = create_csrf_token(token)
            yield test_client, owner, org, email
    finally:
        app.dependency_overrides.clear()


def test_privacy_center_dsar_sla_and_download(client, db):
    api, owner, org, email = client
    page = api.get("/team/privacy")
    assert page.status_code == 200, page.text
    assert "Privacy &amp; data rights" in page.text
    assert "us-east" in page.text

    response = api.post(
        "/team/privacy/requests",
        data={"kind": "access", "subject_email": email, "note": "phase4 gate"},
    )
    assert response.status_code in {200, 303}, response.text
    row = db.query(PrivacyRequest).filter(PrivacyRequest.org_id == org.id).one()
    assert row.kind == PrivacyRequestType.access
    expected_seconds = settings.DSAR_SLA_DAYS * 86400
    assert abs((row.due_at - row.created_at).total_seconds() - expected_seconds) < 5
    assert privacy.sla_state(row) == "on_track"

    download = api.get(f"/team/privacy/requests/{row.id}/download")
    assert download.status_code == 200, download.text
    payload = download.json()
    assert payload["organization"]["id"] == org.id
    assert payload["account"]["email"] == owner.email
    assert any(lead["email"] == email for lead in payload["leads"])
    assert "password_hash" not in download.text
    assert "token_hash" not in download.text
    assert privacy.sla_state(db.get(PrivacyRequest, row.id)) == "completed"


def test_opt_out_suppresses_csv_export(client, db):
    api, _owner, org, email = client
    response = api.post(
        "/team/privacy/requests",
        data={"kind": "opt_out", "subject_email": email},
    )
    assert response.status_code in {200, 303}, response.text
    row = db.query(PrivacyRequest).filter(PrivacyRequest.org_id == org.id).one()
    privacy.complete_privacy_request(db, row)
    db.commit()

    assert db.get(Organization, org.id).sale_opt_out is True
    kinds = {s.kind for s in db.query(SuppressionList).filter(SuppressionList.org_id == org.id).all()}
    assert {"email", "domain"}.issubset(kinds)

    export = api.get("/leads/export?fmt=csv")
    assert export.status_code == 200, export.text
    assert int(export.headers["X-Suppressed-Leads"]) >= 1
    assert email not in export.text


def test_delete_request_removes_leads_and_adds_suppression(client, db):
    api, _owner, org, email = client
    row = privacy.create_privacy_request(
        db, org_id=org.id, requested_by=_owner.id,
        kind=PrivacyRequestType.delete, subject_email=email,
    )
    db.commit()
    result = privacy.complete_privacy_request(db, row)
    db.commit()
    assert result["deleted_leads"] == 1
    assert db.query(Lead).filter(Lead.org_id == org.id, Lead.email == email).count() == 0
    assert db.query(SuppressionList).filter(
        SuppressionList.org_id == org.id, SuppressionList.kind == "email"
    ).count() == 1


def test_log_redaction_removes_pii_and_secrets():
    text = (
        "login jane.doe@example.com phone +1 415 555 2671 "
        "key sk_live_abcdefgh1234 bearer Bearer abcdefgh1234xyz"
    )
    redacted = privacy.redact_pii(text)
    assert "jane.doe@example.com" not in redacted
    assert "415 555 2671" not in redacted
    assert "sk_live_abcdefgh1234" not in redacted
    assert "Bearer abcdefgh1234xyz" not in redacted
    assert "REDACTED_EMAIL" in redacted and "REDACTED_SECRET" in redacted

    record = logging.LogRecord("test", logging.INFO, __file__, 1, "email %s", ("a@b.test",), None)
    assert privacy.PIIRedactingFilter().filter(record) is True
    assert "a@b.test" not in record.getMessage()


def test_secret_rotation_accepts_previous_key(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "rotation-old-key-32chars-long-enough")
    monkeypatch.setattr(settings, "SECRET_KEY_PREVIOUS", None)
    token = create_session_token(7, 3, 0)
    reset, reset_hash = create_reset_token(7)
    assert len(reset_hash) == 64

    monkeypatch.setattr(settings, "SECRET_KEY", "rotation-new-key-32chars-long-enough")
    monkeypatch.setattr(settings, "SECRET_KEY_PREVIOUS", "rotation-old-key-32chars-long-enough")
    assert read_session_token(token) == 7
    assert read_reset_token(reset) == 7

    monkeypatch.setattr(settings, "SECRET_KEY_PREVIOUS", None)
    assert read_session_token(token) is None
    assert read_reset_token(reset) is None


def test_security_headers_and_public_legal_pages(client):
    api, _owner, _org, _email = client
    health = api.get("/healthz")
    assert health.status_code == 200
    assert health.headers["X-Content-Type-Options"] == "nosniff"
    assert health.headers["X-Frame-Options"] == "DENY"
    csp = health.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "base-uri 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "form-action 'self'" in csp

    dpa = api.get("/legal/dpa")
    assert dpa.status_code == 200 and "Data Processing Addendum" in dpa.text
    subs = api.get("/legal/subprocessors")
    assert subs.status_code == 200 and "Subprocessors" in subs.text


def test_eu_uk_launch_requires_legal_signoff():
    base = {
        "APP_ENV": "prod",
        "SECRET_KEY": "phase4-prod-secret-key-32chars-minimum",
        "DATABASE_URL": "postgresql+psycopg2://leadforge:secret@db.internal:5432/leadforge",
        "BASE_URL": "https://leadforge.example.com",
        "ADMIN_PASSWORD": "Prod-Admin-!2345",
        "LAUNCH_REGIONS": "eu,uk",
    }
    with pytest.raises(ValueError, match="DPIA_SIGNED"):
        Settings(**base)
    with pytest.raises(ValueError, match="DPA_SIGNED"):
        Settings(**base, DPIA_SIGNED=True)
    approved = Settings(**base, DPIA_SIGNED=True, DPA_SIGNED=True)
    assert approved.is_prod is True


def test_setup_script_is_non_root_and_uses_canonical_trial():
    script = (ROOT / "scripts" / "setup_vps.sh").read_text(encoding="utf-8")
    assert "User=$APP_USER" in script
    assert "Group=$APP_USER" in script
    assert "User=root" not in script
    assert "TRIAL_CREDITS=25" in script
    assert "TRIAL_DAYS=14" in script
