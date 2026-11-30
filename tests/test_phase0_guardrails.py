from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.auth.deps import _get_current_user
from app.auth.security import (
    create_reset_token,
    create_session_token,
    hash_reset_token,
    read_reset_token,
    read_session_payload,
)
from app.config import Settings
from app.models import (
    CreditLedger,
    Job,
    JobStatus,
    Membership,
    OrgRole,
    Organization,
    PasswordResetToken,
    Payment,
    Role,
    User,
)
from app.responses import safe_referer_target
from app.services import identity
from app.services.provider_tests import validate_external_url
from app.services.wallet import (
    get_credits,
    reserve_credits,
    reverse_payment_credits,
)
from app.worker import _lead_exists_filters, cron_matches


def _org(db):
    user = User(email=f"p0-{uuid.uuid4().hex}@x.test", password_hash="x")
    db.add(user)
    db.flush()
    org = Organization(name="P0 Org", owner_id=user.id)
    db.add(org)
    db.commit()
    return org


def test_prod_rejects_insecure_defaults():
    with pytest.raises(ValidationError):
        Settings(
            APP_ENV="prod",
            SECRET_KEY="change-me-in-prod",
            DATABASE_URL="postgresql+psycopg2://postgres:postgres@127.0.0.1:5432/leadforge",
            BASE_URL="http://127.0.0.1:8000",
        )


def test_reset_token_is_not_a_session_token():
    reset_token, _ = create_reset_token(42)
    session_token = create_session_token(42, 1, 0)

    assert read_reset_token(session_token) is None
    assert read_session_payload(reset_token) == {}
    assert read_reset_token(reset_token) == 42


def test_session_version_invalidation(db):
    user = User(email=f"ver-{uuid.uuid4().hex}@x.test", password_hash="x", session_version=0)
    db.add(user)
    db.commit()
    token = create_session_token(user.id, None, 0)
    request = SimpleNamespace(cookies={"session": token})

    assert _get_current_user(request, db).id == user.id
    user.session_version = 1
    db.commit()
    assert _get_current_user(request, db) is None


def test_refund_debits_credits_once(db):
    org = _org(db)
    payment = Payment(
        org_id=org.id,
        provider="stripe",
        status="captured",
        amount_inr=999,
        currency="USD",
        credits=50,
        credits_granted=50,
        idempotency_key=f"pay-{uuid.uuid4().hex}",
    )
    db.add(payment)
    db.commit()
    db.add(
        CreditLedger(
            org_id=org.id,
            delta=50,
            reason="payment grant",
            payment_id=payment.id,
            idempotency_key="grant-test",
        )
    )
    db.commit()
    assert get_credits(org.id, db) == 50

    key = f"refund-{uuid.uuid4().hex}"
    assert reverse_payment_credits(db, payment, idempotency_key=key) == 50
    # Replay is a no-op: no second debit and no second payout claim.
    assert reverse_payment_credits(db, payment, idempotency_key=key) == 0
    assert get_credits(org.id, db) == 0
    negatives = (
        db.query(CreditLedger)
        .filter(CreditLedger.org_id == org.id, CreditLedger.delta < 0)
        .count()
    )
    assert negatives == 1


def test_reservation_is_once_per_job(db):
    org = _org(db)
    db.add(CreditLedger(org_id=org.id, delta=10, reason="topup"))
    db.commit()
    job = Job(org_id=org.id, type="manual", status=JobStatus.queued)
    db.add(job)
    db.commit()
    job_id = job.id
    reserve_credits(org.id, 4, "job", db, job_id=job_id)
    reserve_credits(org.id, 4, "job retry", db, job_id=job_id)

    assert get_credits(org.id, db) == 6
    rows = (
        db.query(CreditLedger)
        .filter(CreditLedger.idempotency_key == f"job:{job_id}:reservation")
        .count()
    )
    assert rows == 1


def test_csrf_requires_same_origin_for_session_requests():
    from app.main import app

    token = create_session_token(1, None, 0)
    with TestClient(app) as client:
        client.cookies.set("session", token)
        blocked = client.post("/auth/logout", follow_redirects=False)
        assert blocked.status_code == 403
        allowed = client.post(
            "/auth/logout",
            follow_redirects=False,
            headers={"Origin": "http://testserver"},
        )
        assert allowed.status_code in {302, 303}


def test_safe_referer_rejects_external_host():
    request = SimpleNamespace(
        headers={"referer": "https://evil.example/steal"},
        url=SimpleNamespace(netloc="testserver", path="/leads"),
    )
    assert safe_referer_target(request, "/leads") == "/leads"


def test_cron_matches_all_five_fields():
    monday_9 = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
    tuesday_9 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    assert cron_matches("0 9 * * 1", monday_9)
    assert not cron_matches("0 9 * * 1", tuesday_9)
    assert cron_matches("0 9 * * *", tuesday_9)
    assert not cron_matches("0 9 * * 1", monday_9.replace(hour=10))


def test_team_remove_does_not_disable_global_account(db):
    from app.auth.deps import current_membership, current_org_id, require_user
    from app.main import app
    from app.routers.team import router as team_router  # noqa: F401

    owner = User(
        email=f"owner-{uuid.uuid4().hex}@x.test",
        password_hash="x",
        role=Role.tenant_owner,
    )
    member = User(
        email=f"member-{uuid.uuid4().hex}@x.test",
        password_hash="x",
        role=Role.team_member,
    )
    db.add_all([owner, member])
    db.flush()
    org = Organization(name="Team Org", owner_id=owner.id)
    db.add(org)
    db.flush()
    owner_member = Membership(org_id=org.id, user_id=owner.id, role=OrgRole.owner)
    member_member = Membership(org_id=org.id, user_id=member.id, role=OrgRole.member)
    db.add_all([owner_member, member_member])
    db.commit()

    app.dependency_overrides[require_user] = lambda: owner
    app.dependency_overrides[current_membership] = lambda: owner_member
    app.dependency_overrides[current_org_id] = lambda: org.id
    try:
        with TestClient(app) as client:
            response = client.post(
                f"/team/{member_member.id}/remove",
                headers={"Accept": "application/json"},
                follow_redirects=False,
            )
            assert response.status_code in {200, 302, 303}
    finally:
        app.dependency_overrides.clear()

    member_id = member.id
    membership_id = member_member.id
    db.expunge_all()
    assert db.get(User, member_id).is_active is True
    assert db.get(Membership, membership_id) is None


def test_dedupe_filters_use_synthetic_identity(db):
    org = _org(db)
    keyless = {"name": "No identity", "company": "Acme"}
    assert identity.identity_value(keyless).startswith("synthetic|")
    assert _lead_exists_filters(org.id, keyless) is not None
    assert _lead_exists_filters(org.id, {"email": "", "linkedin_url": None}) is None
    assert _lead_exists_filters(org.id, {"email": " A@X.com "}) is not None


def test_provider_ssrf_url_rejected():
    ok, _ = validate_external_url("http://169.254.169.254/latest/meta-data", allow_http=False)
    assert ok is False
