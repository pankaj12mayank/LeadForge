"""Postgres-backed job worker + saved-search scheduler.

Started automatically by the web app; no separate process is required.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, text

from app.db import SessionLocal
from app.models import Job, JobStatus, Lead, Organization, Search, User
from app.services import billing_state, enrich, merge, planner, quota, score, sources
from app.services.provider_vault import resolve_provider_map

log = logging.getLogger("leadforge.worker")
POLL_INTERVAL = 3
STALE_RUNNING_MINUTES = 15


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cron_field_matches(expr: str, value: int, lo: int, hi: int) -> bool:
    if expr == "*":
        return True
    for part in expr.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            step = max(1, int(step_text))
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            start_text, end_text = part.split("-", 1)
            start, end = int(start_text), int(end_text)
        else:
            start = end = int(part)
        if start <= value <= end and (value - start) % step == 0:
            return True
    return False


def cron_matches(cron: str, when: datetime | None = None) -> bool:
    """Match all five cron fields (minute hour day-of-month month day-of-week)."""
    parts = (cron or "").split()
    if len(parts) != 5:
        return False
    when = when or _now()
    minute, hour, dom, month, dow = parts
    # Cron day-of-week: 0 and 7 both mean Sunday.
    dow_value = 0 if when.weekday() == 6 else when.weekday() + 1
    return (
        _cron_field_matches(minute, when.minute, 0, 59)
        and _cron_field_matches(hour, when.hour, 0, 23)
        and _cron_field_matches(dom, when.day, 1, 31)
        and _cron_field_matches(month, when.month, 1, 12)
        and _cron_field_matches(dow, dow_value, 0, 7)
    )


def _touch_lease(db, job: Job, lease_token: str) -> bool:
    result = db.execute(
        text(
            """
            UPDATE jobs SET heartbeat_at = :now
            WHERE id = :id AND status = 'running' AND lease_token = :token
            """
        ),
        {"now": _now(), "id": job.id, "token": lease_token},
    )
    db.commit()
    return bool(result.rowcount)


def _claim_job(db) -> Job | None:
    row = db.execute(
        text(
            """
            SELECT id FROM jobs
            WHERE status = 'queued' AND run_after <= :now
            ORDER BY run_after ASC
            FOR UPDATE SKIP LOCKED
            LIMIT 1
            """
        ),
        {"now": _now()},
    ).fetchone()
    if not row:
        return None
    job_id = row[0]
    lease_token = uuid.uuid4().hex
    db.execute(
        text(
            "UPDATE jobs SET status = 'running', locked_at = :now, heartbeat_at = :now, "
            "lease_token = :token, attempts = attempts + 1 WHERE id = :id"
        ),
        {"now": _now(), "token": lease_token, "id": job_id},
    )
    db.commit()
    return db.get(Job, job_id)


def _recover_stale(db) -> int:
    cutoff = _now() - timedelta(minutes=STALE_RUNNING_MINUTES)
    result = db.execute(
        text(
            """
            UPDATE jobs
            SET status = 'queued', locked_at = NULL, lease_token = NULL, heartbeat_at = NULL
            WHERE status = 'running'
              AND COALESCE(heartbeat_at, locked_at) IS NOT NULL
              AND COALESCE(heartbeat_at, locked_at) < :cutoff
            """
        ),
        {"cutoff": cutoff},
    )
    db.commit()
    return result.rowcount or 0


def _notify_job_status(db, job: Job, event_key: str, context: dict) -> None:
    try:
        from app.services.notifications import send_notification

        search = db.get(Search, job.search_id) if job.search_id else None
        recipient = None
        if search and search.user_id:
            recipient = db.get(User, search.user_id)
        if not recipient:
            org = db.get(Organization, job.org_id)
            if org and org.owner_id:
                recipient = db.get(User, org.owner_id)
        if not recipient or not recipient.email:
            return
        payload = {"query": search.query if search else "Lead search", **context}
        send_notification(event_key, recipient.email, payload, db)
    except Exception as exc:  # noqa: BLE001
        log.warning("job %s %s notification failed: %s", job.id, event_key, exc)


def _fail_job(db, job: Job, error: str) -> None:
    job.status = JobStatus.failed
    job.error = error[:2000]
    db.commit()
    _notify_job_status(db, job, "job_failed", {"error": job.error or "Unknown error"})


def _done_job(db, job: Job, summary: dict) -> None:
    job.status = JobStatus.done
    job.result_summary = summary
    db.commit()
    _notify_job_status(db, job, "job_done", {"lead_count": int(summary.get("delivered") or 0)})


async def _run_sources(org_id, features, plan, limit, providers=None):
    srcs = sources.get_sources(features, providers)
    coros = [s.search(plan.filters, limit) for s in srcs]
    results = await asyncio.gather(*coros, return_exceptions=True)
    leads = []
    for s, res in zip(srcs, results):
        if isinstance(res, Exception):
            log.warning("source %s failed: %s", s.name, res)
            continue
        for lead in res or []:
            lead["org_id"] = org_id
            leads.append(lead)
    return leads


async def _execute_job(org_id, search, plan_features, target, providers=None, llm_provider=None, db=None):
    providers = providers or {}
    plan_obj = await planner.plan_query(
        search.query if search else "leads", features=plan_features, db=db
    )
    raw_leads = await _run_sources(org_id, plan_features, plan_obj, target, providers)
    merged = merge.merge_incoming(raw_leads)
    delivered = merged[:target]

    keys = {}
    for name in ("apollo", "hunter", "skrapp"):
        snap = providers.get(name)
        if snap and snap.configured:
            keys[name] = snap.api_key
    delivered = await enrich.enrich_batch(delivered, keys)
    features = plan_features or {}
    is_pro = features.get("scoring") == "full" or features.get("code") in {
        "pro", "growth", "scale", "enterprise",
    }
    delivered = await score.score_leads(
        delivered, is_pro=is_pro, llm_provider=llm_provider, db=db
    )
    return delivered, {
        "target_count": target,
        "collected": len(raw_leads),
        "deduplicated": len(merged),
    }


def _normalize_identity(value) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip().lower()
    return cleaned or None


def _lead_exists_filters(org_id: int, lead: dict):
    """Build predicates only for identity values actually present on the lead."""
    filters = [Lead.org_id == org_id]
    email = _normalize_identity(lead.get("email"))
    linkedin = _normalize_identity(lead.get("linkedin_url"))
    if email:
        filters.append(func.lower(Lead.email) == email)
    if linkedin:
        filters.append(func.lower(Lead.linkedin_url) == linkedin)
    if len(filters) == 1:
        return None
    return and_(*filters)


def _job_owned(db, job: Job, lease_token: str | None) -> bool:
    if not lease_token:
        return False
    row = db.execute(
        text(
            "SELECT 1 FROM jobs WHERE id = :id AND status = 'running' AND lease_token = :token"
        ),
        {"id": job.id, "token": lease_token},
    ).fetchone()
    return row is not None


def process_job(job_id: int) -> None:
    db = SessionLocal()
    try:
        job = db.get(Job, job_id)
        if not job:
            return
        lease_token = job.lease_token
        if not lease_token:
            # Direct invocations (tests, manual recovery, CLI) have no claimant
            # yet. Take ownership explicitly instead of trusting a bare job id.
            lease_token = uuid.uuid4().hex
            job.lease_token = lease_token
            job.heartbeat_at = _now()
            db.commit()
        if not _job_owned(db, job, lease_token):
            log.warning("job %s is no longer owned by this worker", job_id)
            return
        search = db.get(Search, job.search_id) if job.search_id else None
        org = db.get(Organization, job.org_id)
        if not org:
            _fail_job(db, job, "org not found")
            return

        # One authoritative entitlement view for UI, job creation and workers.
        entitlement = billing_state.entitlements(org.id, db)
        plan_features = dict(entitlement["features"])
        plan_features["code"] = entitlement["plan_code"]
        is_pro = plan_features.get("scoring") == "full" or plan_features.get("code") in {
            "pro", "growth", "scale", "enterprise",
        }

        target = int((job.result_summary or {}).get("target_count", 10) or 10)
        # Legacy admin_test summaries must never bypass billing or entitlements.
        try:
            quota.reserve_credits(org.id, target, f"job {job.id}", db, job_id=job.id)
        except ValueError as exc:
            _fail_job(db, job, str(exc))
            return

        try:
            _touch_lease(db, job, lease_token)
            provider_map = resolve_provider_map(db)
            delivered, summary = asyncio.run(
                _execute_job(org.id, search, plan_features, target, provider_map, None, db)
            )
            _touch_lease(db, job, lease_token)
        except Exception as exc:
            log.exception("job %s execution failed", job.id)
            db.rollback()
            job = db.get(Job, job_id)
            if not job or not _job_owned(db, job, lease_token):
                return
            if int(job.attempts or 0) >= 3:
                _fail_job(db, job, str(exc)[:2000])
                quota.refund_credits(org.id, target, f"job {job.id} failed", db, job_id=job.id)
            else:
                job.status = JobStatus.queued
                job.locked_at = None
                job.lease_token = None
                job.heartbeat_at = None
                job.run_after = _now() + timedelta(minutes=2 ** int(job.attempts or 1))
                db.commit()
            return

        if not _job_owned(db, job, lease_token):
            db.rollback()
            return

        saved = 0
        try:
            for lead in delivered:
                predicates = _lead_exists_filters(org.id, lead)
                if predicates is not None:
                    exists = db.query(Lead).filter(predicates).first()
                    if exists:
                        continue
                db.add(
                    Lead(
                        org_id=org.id,
                        search_id=search.id if search else None,
                        name=lead.get("name"),
                        title=lead.get("title"),
                        company=lead.get("company"),
                        domain=lead.get("domain"),
                        email=lead.get("email"),
                        email_status=lead.get("email_status"),
                        phone=lead.get("phone"),
                        linkedin_url=lead.get("linkedin_url"),
                        location=lead.get("location"),
                        source=lead.get("source"),
                        score=lead.get("score"),
                        tier=lead.get("tier"),
                        pain_point=lead.get("pain_point"),
                        reason=lead.get("reason"),
                        opener=lead.get("opener") if is_pro else None,
                        status="new",
                        raw=lead.get("raw"),
                    )
                )
                db.flush()
                saved += 1
        except Exception as exc:
            log.exception("job %s lead persistence failed", job.id)
            db.rollback()
            job = db.get(Job, job_id)
            if job and _job_owned(db, job, lease_token):
                _fail_job(db, job, str(exc)[:2000])
                quota.refund_credits(org.id, target, f"job {job.id} persistence failed", db, job_id=job.id)
            return

        job = db.get(Job, job_id)
        if not job or not _job_owned(db, job, lease_token):
            db.rollback()
            return

        used = target
        unused = max(0, used - saved)
        if unused:
            quota.refund_credits(org.id, unused, f"job {job.id} unused", db, job_id=job.id)

        job.locked_at = None
        job.lease_token = None
        job.heartbeat_at = None
        summary["delivered"] = saved
        summary["credits_used"] = used - unused
        _done_job(db, job, summary)
        log.info("job %s done: %s", job.id, summary)
    finally:
        db.close()


def enqueue_saved_searches(db) -> int:
    now = _now()
    searches = db.query(Search).filter(Search.is_saved == True).all()  # noqa: E712
    count = 0
    for search in searches:
        cron = search.schedule_cron
        if not cron or not cron_matches(cron, now):
            continue
        already = (
            db.query(Job)
            .filter(Job.search_id == search.id)
            .filter(Job.created_at >= now - timedelta(minutes=15))
            .first()
        )
        if already:
            continue
        db.add(
            Job(
                org_id=search.org_id,
                search_id=search.id,
                type="saved_search",
                status=JobStatus.queued,
                run_after=now,
                result_summary={"target_count": 10},
            )
        )
        count += 1
    if count:
        db.commit()
    return count


def poll_once() -> None:
    """Claim and process at most one queued job; safe to call in a loop."""
    db = SessionLocal()
    try:
        recovered = _recover_stale(db)
        if recovered:
            log.info("recovered %s stale jobs", recovered)
        job = _claim_job(db)
        enqueue_saved_searches(db)
        if job:
            process_job(job.id)
    except Exception as exc:  # noqa: BLE001
        log.exception("worker loop error: %s", exc)
    finally:
        db.close()


def run_forever(stop_event=None) -> None:
    """Run the worker until `stop_event` is set (or forever if omitted)."""
    log.info("LeadForge worker starting")
    while stop_event is None or not stop_event.is_set():
        poll_once()
        if stop_event is None:
            time.sleep(POLL_INTERVAL)
        elif stop_event.wait(POLL_INTERVAL):
            break
    log.info("LeadForge worker stopped")
