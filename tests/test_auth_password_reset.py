"""Route-level tests for the forgot/reset password flow (Phase 7 audit gap fix)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.auth.security import hash_password, verify_password
from app.db import get_db
from app.main import app
from app.models import PasswordResetToken, Role, User
from app.auth import router as auth_router_module


@pytest.fixture()
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def _make_user(db, email: str) -> User:
    user = User(
        email=email,
        password_hash=hash_password("OldPass123!"),
        name="Reset Target",
        role=Role.tenant_owner,
        is_active=True,
    )
    db.add(user)
    db.commit()
    return user


def _install_auth_stubs(monkeypatch, sent: list):
    monkeypatch.setattr("app.auth.router.check_rate_limit", lambda *args, **kwargs: True)
    monkeypatch.setattr("app.auth.router.send_notification", lambda event_key, to, context, db=None: sent.append((event_key, to)) or True)


def test_forgot_password_creates_reset_token_and_redirects(client, db, monkeypatch):
    user = _make_user(db, f"reset-{uuid.uuid4().hex[:10]}@x.test")
    sent = []
    _install_auth_stubs(monkeypatch, sent)

    response = client.post("/auth/forgot", data={"email": user.email}, follow_redirects=False)

    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/auth/forgot")

    rows = (
        db.query(PasswordResetToken)
        .filter(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))
        .all()
    )
    assert len(rows) == 1
    assert rows[0].expires_at > datetime.now(timezone.utc)
    assert sent and sent[0][0] == "password_reset"
    assert sent[0][1] == user.email


def test_forgot_password_unknown_email_still_redirects_ok(client, db, monkeypatch):
    user = _make_user(db, f"reset-{uuid.uuid4().hex[:10]}@x.test")
    monkeypatch.setattr("app.auth.router.check_rate_limit", lambda *args, **kwargs: True)
    monkeypatch.setattr("app.auth.router.send_notification", lambda event_key, to, context, db=None: True)

    response = client.post("/auth/forgot", data={"email": "nobody@nowhere.x.test"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/auth/forgot")
    assert (
        db.query(PasswordResetToken).filter(PasswordResetToken.user_id == user.id).count() == 0
    )


def test_reset_password_with_valid_token_rotates_password(client, db, monkeypatch):
    user = _make_user(db, f"reset-{uuid.uuid4().hex[:10]}@x.test")
    captured: dict[str, str] = {}

    real_create_reset_token = auth_router_module.create_reset_token

    def _capture(user_id):
        token, token_hash = real_create_reset_token(user_id)
        captured["token"] = token
        return token, token_hash

    monkeypatch.setattr("app.auth.router.check_rate_limit", lambda *args, **kwargs: True)
    monkeypatch.setattr("app.auth.router.send_notification", lambda event_key, to, context, db=None: True)
    monkeypatch.setattr("app.auth.router.create_reset_token", _capture)

    forgot = client.post("/auth/forgot", data={"email": user.email}, follow_redirects=False)
    assert forgot.status_code == 303
    token = captured["token"]

    reset = client.post("/auth/reset", data={"token": token, "password": "NewPass123!"}, follow_redirects=False)

    assert reset.status_code == 303
    assert reset.headers["location"].startswith("/auth/login")

    db.expire_all()
    fresh = db.get(User, user.id)
    assert verify_password("NewPass123!", fresh.password_hash)
    assert not verify_password("OldPass123!", fresh.password_hash)

    rows = (
        db.query(PasswordResetToken)
        .filter(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))
        .all()
    )
    assert len(rows) == 0


def test_reset_password_with_invalid_token_is_rejected(client, db, monkeypatch):
    monkeypatch.setattr("app.auth.router.check_rate_limit", lambda *args, **kwargs: True)
    monkeypatch.setattr("app.auth.router.send_notification", lambda event_key, to, context, db=None: True)

    response = client.post("/auth/reset", data={"token": "totally-bogus-token", "password": "NewPass123!"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/auth/forgot")
