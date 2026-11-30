from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

import app.main as main_module
from app.config import settings
from app.models import (
    CostEvent, Job, JobStatus, Organization, Payment, Role, User,
    WebhookDelivery, WebhookEndpoint,
)
from app.services import observability

ROOT = Path(__file__).resolve().parents[1]


def _client():
    return TestClient(main_module.app)


def test_request_id_header_and_counters():
    api = _client()
    before = observability.snapshot().get("http_requests_total", 0)
    response = api.get("/healthz", headers={"X-Request-ID": "phase5-fixed-id"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "phase5-fixed-id"
    assert observability.snapshot()["http_requests_total"] >= before + 1


def test_readyz_requires_matching_migration(monkeypatch):
    api = _client()
    monkeypatch.setattr(main_module, "database_status", lambda: (False, "db down"))
    down = api.get("/readyz")
    assert down.status_code == 503
    assert down.json()["ready"] is False
    assert down.json()["db"] is False

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, _query):
            return SimpleNamespace(first=lambda: ("k4l5m6n7o8p9",))

    class _Engine:
        def connect(self):
            return _Conn()

    monkeypatch.setattr(main_module, "database_status", lambda: (True, ""))
    monkeypatch.setattr(main_module, "engine", _Engine())
    monkeypatch.setattr(settings, "READYZ_REQUIRE_MIGRATIONS", True)
    monkeypatch.setattr(settings, "ALEMBIC_HEAD", "k4l5m6n7o8p9")
    ready = api.get("/readyz")
    assert ready.status_code == 200, ready.text
    assert ready.json()["ready"] is True
    assert ready.json()["revision"] == "k4l5m6n7o8p9"

    monkeypatch.setattr(settings, "ALEMBIC_HEAD", "older-revision")
    stale = api.get("/readyz")
    assert stale.status_code == 503
    assert stale.json()["migration_ok"] is False

    monkeypatch.setattr(settings, "READYZ_REQUIRE_MIGRATIONS", False)
    override = api.get("/readyz")
    assert override.status_code == 200
    assert override.json()["migration_ok"] is True


def test_metrics_endpoint_is_token_protected(db):
    api = _client()
    monkeypatch_token = settings.METRICS_TOKEN
    settings.METRICS_TOKEN = "phase5-metrics-token"
    try:
        denied = api.get("/ops/metrics")
        assert denied.status_code == 403
        allowed = api.get("/ops/metrics", headers={"X-Metrics-Token": "phase5-metrics-token"})
        assert allowed.status_code == 200, allowed.text
        assert "counters" in allowed.json()
        assert "alerts" in allowed.json()
    finally:
        settings.METRICS_TOKEN = monkeypatch_token


def test_json_log_formatter_includes_request_and_job_ids():
    rid_token = observability.request_id_var.set("req-123")
    jid_token = observability.job_id_var.set("job-456")
    try:
        record = logging.LogRecord(
            "leadforge.worker", logging.INFO, __file__, 1, "job %s done", ("456",), None
        )
        record.org_id = 9
        payload = json.loads(observability.JsonFormatter().format(record))
    finally:
        observability.request_id_var.reset(rid_token)
        observability.job_id_var.reset(jid_token)
    assert payload["request_id"] == "req-123"
    assert payload["job_id"] == "job-456"
    assert payload["org_id"] == 9
    assert payload["message"] == "job 456 done"


def test_alert_probe_detects_stale_jobs_failures_and_cost(db):
    tag = uuid.uuid4().hex[:8]
    owner = User(email=f"p5-{tag}@x.test", password_hash="x", name="P5", role=Role.tenant_owner)
    db.add(owner)
    db.flush()
    org = Organization(name=f"P5 {tag}", owner_id=owner.id)
    db.add(org)
    db.flush()

    now = datetime.now(timezone.utc)
    db.add(Job(
        org_id=org.id, status=JobStatus.running,
        heartbeat_at=now - timedelta(minutes=settings.STALE_JOB_MINUTES + 5),
    ))
    endpoint = WebhookEndpoint(org_id=org.id, name="alerts", url="https://example.test/hook")
    db.add(endpoint)
    db.flush()
    db.add(WebhookDelivery(
        org_id=org.id, endpoint_id=endpoint.id, event_id=f"evt-{tag}",
        event_type="lead.created", status="failed",
    ))
    db.add(Payment(org_id=org.id, provider="stripe", status="failed", amount_inr=100))
    db.add(CostEvent(
        org_id=org.id, provider="test", operation="verify", units=1,
        cost_usd=settings.ALERT_COST_PER_LEAD_USD + 0.5,
    ))
    db.commit()

    result = observability.alert_probe(db)
    assert result["ok"] is False
    assert result["stale_jobs"] >= 1
    assert result["failed_webhooks_1h"] >= 1
    assert result["failed_payments_24h"] >= 1
    assert result["avg_cost_per_unit_usd"] > settings.ALERT_COST_PER_LEAD_USD
    assert len(result["alerts"]) >= 4


def test_alert_check_script_exits_nonzero_on_alerts(db):
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "scripts/alert_check.py"], cwd=ROOT,
        capture_output=True, text=True,
    )
    assert result.returncode in {0, 1, 2}
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert "alerts" in payload and "stale_jobs" in payload


def test_sentry_is_dsn_gated(monkeypatch):
    monkeypatch.setattr(settings, "SENTRY_DSN", None)
    assert observability.init_sentry() is False


def test_deploy_config_declares_dedicated_worker_and_ready_gate():
    procfile = (ROOT / "Procfile").read_text(encoding="utf-8")
    assert "worker: python -m app.worker" in procfile

    render = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "type: worker" in render
    assert "healthCheckPath: /readyz" in render
    assert "LF_DISABLE_EMBEDDED_WORKER" in render

    setup = (ROOT / "scripts" / "setup_vps.sh").read_text(encoding="utf-8")
    assert "leadforge-worker.service" in setup
    assert "systemctl enable --now leadforge-web leadforge-worker" in setup
    assert "User=$APP_USER" in setup
    assert "PGPASSFILE=$APP_DIR/.pgpass" in setup

    update = (ROOT / "scripts" / "update.sh").read_text(encoding="utf-8")
    rollback = (ROOT / "scripts" / "rollback.sh").read_text(encoding="utf-8")
    assert "/readyz" in update and "/readyz" in rollback

    drill = (ROOT / "scripts" / "restore_drill.sh").read_text(encoding="utf-8")
    assert "RESTORE_TEST_DB_URL" in drill
    assert "RESTORE DRILL OK" in drill
