"""Regression tests for the config-first launch readiness checker."""
from __future__ import annotations

import importlib

import pytest

lr = importlib.import_module("scripts.launch_readiness")

HEAD = "k4l5m6n7o8p9"


class _Result:
    def __init__(self, row):
        self._row = row

    def first(self):
        return self._row


class _Query:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeSession:
    def __init__(self, revision, plans=(), packs=()):
        self.revision = revision
        self.plans = list(plans)
        self.packs = list(packs)
        self.closed = False

    def execute(self, statement):
        if "version_num" in str(statement):
            return _Result((self.revision,) if self.revision else None)
        return _Result(None)

    def query(self, model):
        if model.__name__ == "Plan":
            return _Query(self.plans)
        if model.__name__ == "CreditPackage":
            return _Query(self.packs)
        raise AssertionError(f"unexpected model {model!r}")

    def close(self):
        self.closed = True


def _install(monkeypatch, session):
    from app.config import settings
    import app.db as db_module

    monkeypatch.setattr(settings, "READYZ_REQUIRE_MIGRATIONS", True)
    monkeypatch.setattr(settings, "ALEMBIC_HEAD", HEAD)
    monkeypatch.setattr(db_module, "SessionLocal", lambda: session)


def _by_id(checks, check_id):
    return next(c for c in checks if c["id"] == check_id)


def test_check_db_readiness_uses_alembic_revision(monkeypatch):
    session = _FakeSession(HEAD)
    _install(monkeypatch, session)

    checks = lr.check_db()

    assert _by_id(checks, "DB_CONNECT")["status"] == "PASS"
    readiness = _by_id(checks, "READYZ")
    assert readiness["status"] == "PASS"
    assert HEAD in readiness["detail"]
    assert _by_id(checks, "CREDIT_PACKAGE_STRIPE_IDS")["status"] == "PASS"
    assert not [c for c in checks if c["id"] == "DB_CHECKS"]
    assert session.closed is True


def test_check_db_flags_stale_migration(monkeypatch):
    _install(monkeypatch, _FakeSession("old-revision"))

    checks = lr.check_db()

    readiness = _by_id(checks, "READYZ")
    assert readiness["status"] == "BLOCK"
    assert HEAD in readiness["detail"]


def test_check_db_uses_credit_package_code(monkeypatch):
    pack = type("Pack", (), {"code": "starter", "stripe_price_id": None})()
    session = _FakeSession(HEAD, packs=[pack])
    _install(monkeypatch, session)

    checks = lr.check_db()

    packages = _by_id(checks, "CREDIT_PACKAGE_STRIPE_IDS")
    assert packages["status"] == "WARN"
    assert "starter" in packages["detail"]
    assert not [c for c in checks if c["id"] == "DB_CHECKS"]


@pytest.mark.parametrize("require_migrations", [True, False])
def test_check_db_honors_readyz_migration_override(monkeypatch, require_migrations):
    from app.config import settings

    session = _FakeSession("old-revision")
    _install(monkeypatch, session)
    monkeypatch.setattr(settings, "READYZ_REQUIRE_MIGRATIONS", require_migrations)

    status = _by_id(lr.check_db(), "READYZ")["status"]

    assert status == ("BLOCK" if require_migrations else "PASS")
