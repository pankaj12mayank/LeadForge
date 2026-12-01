from __future__ import annotations

import asyncio
import logging
import time

import pytest
from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

import app.db as dbmod
import app.main as mainmod
import app.worker as worker


class _FakeSession:
    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _reset_db_error_state(monkeypatch):
    monkeypatch.setattr(worker, "_last_db_error_log", 0.0)
    yield


def test_poll_once_logs_outage_once_without_traceback(caplog, monkeypatch):
    monkeypatch.setattr(worker, "SessionLocal", lambda: _FakeSession())

    def _boom(_db):
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(worker, "_recover_stale", _boom)

    with caplog.at_level(logging.ERROR, logger="leadforge.worker"):
        worker.poll_once()
        worker.poll_once()

    outage_logs = [
        record.getMessage()
        for record in caplog.records
        if "database unreachable" in record.getMessage()
    ]
    assert len(outage_logs) == 1
    assert "connection refused" in outage_logs[0]
    assert "Traceback" not in caplog.text


def test_poll_once_logs_recovery_after_outage(caplog, monkeypatch):
    async def _no_deliveries(_db):
        return []

    monkeypatch.setattr(worker, "SessionLocal", lambda: _FakeSession())
    monkeypatch.setattr(worker, "_recover_stale", lambda _db: 0)
    monkeypatch.setattr(worker, "_claim_job", lambda _db: None)
    monkeypatch.setattr(worker, "enqueue_saved_searches", lambda _db: 0)
    monkeypatch.setattr(worker.webhooks, "deliver_pending", _no_deliveries)
    worker._last_db_error_log = time.monotonic()

    with caplog.at_level(logging.INFO, logger="leadforge.worker"):
        worker.poll_once()

    assert any("database reachable again" in r.getMessage() for r in caplog.records)
    assert worker._last_db_error_log == 0.0


def test_database_status_reports_unreachable(monkeypatch):
    from sqlalchemy import create_engine

    bad_engine = create_engine(
        "postgresql+psycopg2://postgres@127.0.0.1:1/nope",
        pool_pre_ping=True,
    )
    monkeypatch.setattr(dbmod, "engine", bad_engine)
    try:
        reachable, reason = dbmod.database_status()
    finally:
        bad_engine.dispose()
    assert reachable is False
    assert reason


def test_lifespan_skips_embedded_worker_when_db_unreachable(monkeypatch, caplog):
    def _must_not_start(*_args, **_kwargs):
        raise AssertionError("embedded worker must not start without a database")

    monkeypatch.setattr(mainmod.settings, "LF_DISABLE_EMBEDDED_WORKER", False)
    monkeypatch.setattr(mainmod, "database_status", lambda: (False, "connection refused"))
    monkeypatch.setattr(worker, "run_forever", _must_not_start)
    monkeypatch.setattr(mainmod, "_worker_thread", None)
    monkeypatch.setattr(mainmod, "_worker_stop", None)

    async def _exercise_lifespan():
        async with mainmod.lifespan(FastAPI()):
            return None

    with caplog.at_level(logging.ERROR):
        asyncio.run(_exercise_lifespan())

    assert any("embedded worker disabled" in r.getMessage() for r in caplog.records)
    assert mainmod._worker_thread is None
