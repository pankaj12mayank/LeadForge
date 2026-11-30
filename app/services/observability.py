"""Operational observability: request/job IDs, JSON logs, metrics and alerts."""
from __future__ import annotations

import json
import logging
import threading
from collections import Counter
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.config import settings
from app.models import CostEvent, Job, JobStatus, Payment, WebhookDelivery

request_id_var: ContextVar[str] = ContextVar("lf_request_id", default="-")
job_id_var: ContextVar[str] = ContextVar("lf_job_id", default="-")

_COUNTERS: Counter[str] = Counter()
_COUNTER_LOCK = threading.Lock()


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_var.get(),
            "job_id": job_id_var.get(),
        }
        for key in ("org_id", "event_id", "provider", "status_code"):
            if key in record.__dict__:
                payload[key] = record.__dict__[key]
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_json_logging() -> None:
    if settings.LOG_FORMAT.lower() != "json":
        return
    formatter = JsonFormatter()
    root = logging.getLogger()
    for handler in root.handlers:
        handler.setFormatter(formatter)


def init_sentry() -> bool:
    """Initialize Sentry only when a DSN is configured; never break startup."""
    if not settings.SENTRY_DSN:
        return False
    try:
        import sentry_sdk
    except ImportError:
        logging.getLogger("leadforge.ops").warning(
            "SENTRY_DSN is set but sentry-sdk is not installed"
        )
        return False
    sentry_sdk.init(
        dsn=settings.SENTRY_DSN,
        environment=settings.APP_ENV,
        traces_sample_rate=settings.SENTRY_TRACES_SAMPLE_RATE,
    )
    return True


def increment(name: str, amount: int = 1) -> None:
    with _COUNTER_LOCK:
        _COUNTERS[name] += int(amount)


def snapshot() -> dict[str, int]:
    with _COUNTER_LOCK:
        return dict(_COUNTERS)


def stale_job_count(db: Session, *, now: datetime | None = None) -> int:
    """Running jobs whose heartbeat is older than the configured freshness window."""
    at = now or datetime.now(timezone.utc)
    cutoff = at - timedelta(minutes=max(1, settings.STALE_JOB_MINUTES))
    return int(db.query(func.count(Job.id)).filter(
        Job.status == JobStatus.running,
        or_(
            Job.heartbeat_at.is_(None),
            Job.heartbeat_at < cutoff,
        ),
    ).scalar() or 0)


def alert_probe(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """Database-backed alert probe used by scripts/alert_check.py."""
    at = now or datetime.now(timezone.utc)
    stale = stale_job_count(db, now=at)
    failed_webhooks = int(db.query(func.count(WebhookDelivery.id)).filter(
        WebhookDelivery.status == "failed",
        WebhookDelivery.created_at >= at - timedelta(hours=1),
    ).scalar() or 0)
    failed_payments = int(db.query(func.count(Payment.id)).filter(
        Payment.status == "failed",
        Payment.created_at >= at - timedelta(hours=24),
    ).scalar() or 0)

    cost_from = at - timedelta(hours=1)
    cost_rows = db.query(CostEvent.cost_usd, CostEvent.units).filter(
        CostEvent.created_at >= cost_from, CostEvent.units > 0
    ).all()
    cost_usd = sum(float(row[0] or 0) for row in cost_rows)
    units = sum(int(row[1] or 0) for row in cost_rows)
    avg_cost = (cost_usd / units) if units else 0.0

    alerts: list[str] = []
    if stale:
        alerts.append(f"{stale} stale running job(s)")
    if failed_webhooks:
        alerts.append(f"{failed_webhooks} failed webhook delivery(ies) in last hour")
    if failed_payments:
        alerts.append(f"{failed_payments} failed payment(s) in last 24h")
    if avg_cost > settings.ALERT_COST_PER_LEAD_USD:
        alerts.append(
            f"cost per unit ${avg_cost:.4f} exceeds ${settings.ALERT_COST_PER_LEAD_USD:.4f}"
        )

    return {
        "ok": not alerts,
        "checked_at": at.isoformat(),
        "stale_jobs": stale,
        "failed_webhooks_1h": failed_webhooks,
        "failed_payments_24h": failed_payments,
        "avg_cost_per_unit_usd": round(avg_cost, 6),
        "alerts": alerts,
    }
