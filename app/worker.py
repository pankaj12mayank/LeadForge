"""Postgres-backed job worker + saved-search scheduler.

Started automatically by the web app; no separate process is required.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, or_, text
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.db import SessionLocal
from app.models import (
    Job, JobStatus, Lead, LeadProvenance, LeadVerification, Organization, Search, User,
)
from app.services import (
    billing_state, cost, enrich, identity, merge, observability, planner, privacy, quota, score,
    sources, suppression, verification, webhooks,
)
from app.services.domain_cache import DomainCache
from app.services.http import close_http_client, gather_limited, get_http_client
from app.services.provider_vault import resolve_provider_map
from app.services.sources.registry import policy_for

log = logging.getLogger("leadforge.worker")
POLL_INTERVAL = 3
STALE_RUNNING_MINUTES = 15
DB_ERROR_COOLDOWN_SECONDS = 60
_last_db_error_log = 0.0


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


def _mark_finished(job: Job, summary: dict | None = None) -> None:
    if job.started_at is None:
        return
    finished = _now()
    job.finished_at = finished
    job.duration_ms = max(0, int((finished - job.started_at).total_seconds() * 1000))
    if summary is not None:
        summary["duration_ms"] = job.duration_ms


def _fail_job(db, job: Job, error: str) -> None:
    job.status = JobStatus.failed
    job.error = error[:2000]
    _mark_finished(job)
    db.commit()
    _notify_job_status(db, job, "job_failed", {"error": job.error or "Unknown error"})


def _done_job(db, job: Job, summary: dict) -> None:
    job.status = JobStatus.done
    _mark_finished(job, summary)
    job.result_summary = summary
    db.commit()
    _notify_job_status(db, job, "job_done", {"lead_count": int(summary.get("delivered") or 0)})


_enrich_cache = DomainCache()


async def _run_sources(
    org_id, features, plan, limit, providers=None, *, client=None, db=None,
    job_id=None, state=None,
):
    srcs = sources.get_sources(
        features, providers, region=getattr(plan, "region", None), client=client
    )
    results = await gather_limited(
        srcs,
        lambda src: src.search(plan.filters, limit, client=client),
        limit=settings.SOURCE_CONCURRENCY,
        return_exceptions=True,
    )
    leads = []
    report: list[dict] = []
    query_hash = cost.query_hash(plan.filters)
    for src, res in zip(srcs, results):
        failed = isinstance(res, BaseException)
        if failed:
            log.warning("source %s failed: %s", src.name, res)
            report.append({"source": src.name, "returned": 0, "error": str(res)[:300]})
            continue
        policy = getattr(src, "policy", None) or policy_for(src.name).as_dict()
        for lead in res or []:
            lead["org_id"] = org_id
            lead["source"] = lead.get("source") or src.name
            lead["_lf_policy"] = policy
            lead["_lf_provenance"] = {
                "source_key": src.name,
                "source_type": policy.get("cost_class", "free"),
                "source_url": cost.source_reference(lead),
                "query_hash": query_hash,
                "captured_at": _now().isoformat(),
            }
            leads.append(lead)
        entry = {"source": src.name, "returned": len(res or [])}
        source_error = getattr(src, "last_error", None)
        if source_error:
            # Fail-soft sources return [] on error; keep the reason so a
            # zero-lead run can explain itself on the job page.
            entry["error"] = str(source_error)[:300]
        report.append(entry)
        if db is not None:
            estimate = cost.SOURCE_COST_USD.get(src.name, 0.0)
            if estimate:
                cost.record_cost(
                    db,
                    provider=src.name,
                    operation="source_search",
                    cost_usd=estimate,
                    org_id=org_id,
                    job_id=job_id,
                    units=len(res or []),
                    success=True,
                )
    if state is not None:
        state["source_report"] = report
    return leads


# Plan feature -> (vault keys that satisfy it, label). Used only to decide
# whether *any* paid source was available; the user-facing warning stays
# provider-agnostic so members never learn per-provider readiness.
_PAID_SOURCE_OPTIONS = {
    "apollo": (("apollo",), "Apollo"),
    "websearch": (("tavily", "serper"), "web search"),
    "places": (("google_places",), "Google Places"),
    "hunter": (("hunter",), "Hunter"),
    "skrapp": (("skrapp",), "Skrapp"),
}


def _zero_lead_warnings(features, providers, report) -> list[str]:
    """Explain on the job page why a finished run delivered no leads."""
    warnings: list[str] = []
    providers = providers or {}
    allowed = set((features or {}).get("sources") or [])

    def _ready(key: str) -> bool:
        snap = providers.get(key)
        return bool(snap and snap.enabled and snap.configured)

    paid_keys = {
        key
        for option, (keys, _label) in _PAID_SOURCE_OPTIONS.items()
        if option in allowed
        for key in keys
    }
    paid_ready = any(_ready(key) for key in paid_keys)
    if paid_keys and not paid_ready:
        warnings.append(
            "This run could not use any paid lead source (no provider API keys "
            "are configured). Only the free public directories were used — they "
            "match business names and locations, not roles, intent or funding stage."
        )
    if report is None:
        return warnings
    if not report:
        warnings.append(
            "No lead source ran for this job — enable a source for this plan and rerun."
        )
        return warnings
    errors = [f"{e['source']} ({e['error']})" for e in report if e.get("error")]
    if errors:
        shown = "; ".join(errors[:4])
        if len(errors) > 4:
            shown += f" (+{len(errors) - 4} more)"
        warnings.append("Source errors: " + shown + ".")
    if not errors:
        if paid_keys and not paid_ready:
            warnings.append(
                "Ask your system administrator to configure lead-source API keys, "
                "or simplify the query so the free directories can match it, then rerun."
            )
        else:
            warnings.append(
                "Every source that ran found no matches for this query — try a "
                "broader or simpler query."
            )
    return warnings


async def _execute_job(
    org_id, search, plan_features, target, providers=None, llm_provider=None, db=None,
    *, job_id=None, state=None, client=None, cache=None,
):
    providers = providers or {}
    state = state if state is not None else {}
    client = client or get_http_client()
    cache = cache or _enrich_cache
    plan_obj = await planner.plan_query(
        search.query if search else "leads", features=plan_features, db=db
    )
    raw_leads = await _run_sources(
        org_id, plan_features, plan_obj, target, providers,
        client=client, db=db, job_id=job_id, state=state,
    )

    # Dedupe and suppress before any credit is reserved: re-runs and opted-out
    # identities must never consume wallet balance.
    merged = merge.merge_incoming(raw_leads)
    deduplicated = len(merged)
    if db is not None:
        merged, suppressed = suppression.filter_leads(db, org_id, merged)
    else:
        suppressed = 0
    if db is not None:
        merged = merge.merge_against_org(merged, org_id, db)
    delivered = merged[:target]
    reserved = len(delivered)

    if db is not None and job_id is not None:
        quota.reserve_credits(org_id, reserved, f"job {job_id}", db, job_id=job_id)
    state["reserved"] = reserved
    state["region"] = getattr(plan_obj, "region", None)

    keys = {}
    for name in ("apollo", "hunter", "skrapp"):
        snap = providers.get(name)
        if snap and snap.configured:
            keys[name] = snap.api_key
    delivered = await enrich.enrich_batch(delivered, keys, client=client, cache=cache)
    if db is not None:
        for lead in delivered:
            spend = float(lead.pop("_enrichment_cost_usd", 0.0) or 0.0)
            if spend:
                cost.record_cost(
                    db,
                    provider=lead.get("enrichment_source") or "enrichment",
                    operation="email_enrich",
                    cost_usd=spend,
                    org_id=org_id,
                    job_id=job_id,
                    success=bool(lead.get("email")),
                )

    features = plan_features or {}
    is_pro = features.get("scoring") == "full" or features.get("code") in {
        "pro", "growth", "scale", "enterprise",
    }
    delivered = await score.score_leads(
        delivered, is_pro=is_pro, llm_provider=llm_provider, db=db,
        org_id=org_id, job_id=job_id,
    )
    for lead in delivered:
        lead["_lf_verifications"] = verification.verify_lead(lead)

    summary = {
        "target_count": target,
        "collected": len(raw_leads),
        "deduplicated": deduplicated,
        "suppressed": suppressed,
        "post_org_dedupe": len(merged),
        "reserved": reserved,
        "region": getattr(plan_obj, "region", None),
        "query_hash": cost.query_hash(plan_obj.filters),
    }
    report = state.get("source_report")
    if report is not None:
        summary["sources"] = report
    if not delivered:
        if raw_leads:
            summary["warnings"] = [
                f"All {len(raw_leads)} matches were duplicates of leads you "
                "already have or were suppressed by the opt-out list — there "
                "was nothing new to deliver."
            ]
        else:
            summary["warnings"] = _zero_lead_warnings(plan_features, providers, report)
    return delivered, summary


async def _run_pipeline(
    org_id, search, plan_features, target, providers, llm_provider, db, *, job_id, state, client=None
):
    """Run one job with an event-loop-scoped shared HTTP client.

    `process_job` uses `asyncio.run` per job. Closing a process-wide client at
    the end of that loop prevents pooled connections from being reused by a
    later, different event loop.
    """
    owns_client = client is None
    client = client or get_http_client()
    try:
        return await _execute_job(
            org_id, search, plan_features, target, providers, llm_provider, db,
            job_id=job_id, state=state, client=client,
        )
    finally:
        if owns_client:
            await close_http_client()


def _normalize_identity(value) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip().lower()
    return cleaned or None


def _lead_exists_filters(org_id: int, lead: dict):
    """Build predicates only for identity values actually present on the lead."""
    conditions = []
    identity_key = lead.get("identity_key") or identity.identity_value(lead)
    email = _normalize_identity(lead.get("email"))
    linkedin = _normalize_identity(lead.get("linkedin_url"))
    domain = identity.norm_domain(lead.get("domain"))
    name = identity.norm(lead.get("name"))
    if identity_key:
        conditions.append(Lead.identity_key == identity_key)
    if email:
        conditions.append(func.lower(Lead.email) == email)
    if linkedin:
        conditions.append(func.lower(Lead.linkedin_url) == linkedin)
    if domain and name:
        conditions.append(and_(func.lower(Lead.domain) == domain, func.lower(Lead.name) == name))
    if not conditions:
        return None
    return and_(Lead.org_id == org_id, or_(*conditions))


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


def _provenance_for(
    lead: dict, lead_id: int, org_id: int, job_id: int | None, summary: dict
) -> LeadProvenance:
    meta = lead.get("_lf_provenance") or {}
    policy = lead.get("_lf_policy") or policy_for(str(lead.get("source") or "unknown")).as_dict()
    field_paths = [key for key in (
        "name", "title", "company", "domain", "email", "phone", "linkedin_url", "location"
    ) if lead.get(key)]
    return LeadProvenance(
        lead_id=lead_id,
        org_id=org_id,
        job_id=job_id,
        source_key=meta.get("source_key") or lead.get("source") or "unknown",
        source_type=meta.get("source_type") or policy.get("cost_class") or "unknown",
        source_url=meta.get("source_url") or cost.source_reference(lead),
        field_paths=field_paths,
        query_hash=meta.get("query_hash") or summary.get("query_hash"),
        captured_at=_now(),
        policy_snapshot=policy,
        raw_reference={"raw": lead.get("raw"), "enrichment_source": lead.get("enrichment_source")},
    )


def process_job(job_id: int) -> None:
    db = SessionLocal()
    state: dict[str, object] = {}
    _job_token = observability.job_id_var.set(str(job_id))
    observability.increment("jobs_processed_total")
    try:
        job = db.get(Job, job_id)
        if not job:
            return
        lease_token = job.lease_token
        if not lease_token:
            # Direct invocations (tests, manual recovery, CLI) have no claimant
            # yet. Take ownership explicitly instead of trusting a bare job id.
            lease_token = uuid.uuid4().hex
            job.status = JobStatus.running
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
        plan_features["org_id"] = org.id
        plan_features["job_id"] = job.id
        is_pro = plan_features.get("scoring") == "full" or plan_features.get("code") in {
            "pro", "growth", "scale", "enterprise",
        }

        target = int((job.result_summary or {}).get("target_count", 10) or 10)
        # Cheap feasibility gate only; authoritative reservation happens after
        # dedupe and suppression so duplicates are never charged.
        if not quota.has_credits(org.id, 1, db):
            _fail_job(db, job, "Insufficient credits")
            return

        job.started_at = _now()
        job.finished_at = None
        job.duration_ms = None
        db.commit()

        try:
            _touch_lease(db, job, lease_token)
            byo_org_id = (
                org.id
                if settings.KEY_MODE == "byo" and plan_features.get("byo_keys")
                else None
            )
            provider_map = resolve_provider_map(db, org_id=byo_org_id)
            delivered, summary = asyncio.run(
                _run_pipeline(
                    org.id, search, plan_features, target, provider_map, None, db,
                    job_id=job.id, state=state,
                )
            )
            _touch_lease(db, job, lease_token)
        except Exception as exc:
            log.exception("job %s execution failed", job.id)
            db.rollback()
            job = db.get(Job, job_id)
            if not job or not _job_owned(db, job, lease_token):
                return
            reserved = int(state.get("reserved") or 0)
            if int(job.attempts or 0) >= 3:
                _fail_job(db, job, str(exc)[:2000])
                quota.refund_credits(org.id, reserved, f"job {job.id} failed", db, job_id=job.id)
            else:
                job.status = JobStatus.queued
                job.locked_at = None
                job.lease_token = None
                job.heartbeat_at = None
                job.started_at = None
                job.finished_at = None
                job.duration_ms = None
                job.run_after = _now() + timedelta(minutes=2 ** int(job.attempts or 1))
                db.commit()
            return

        if not _job_owned(db, job, lease_token):
            db.rollback()
            return

        reserved = int(state.get("reserved") or summary.get("reserved") or 0)
        saved = 0
        provenance_count = 0
        verification_count = 0
        try:
            for lead in delivered:
                predicates = _lead_exists_filters(org.id, lead)
                if predicates is not None:
                    exists = db.query(Lead).filter(predicates).first()
                    if exists:
                        continue
                row = Lead(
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
                    identity_key=lead.get("identity_key") or identity.identity_value(lead),
                    raw=lead.get("raw"),
                )
                db.add(row)
                db.flush()

                db.add(_provenance_for(lead, row.id, org.id, job.id, summary))
                provenance_count += 1
                checks = lead.get("_lf_verifications") or verification.verify_lead(lead)
                for check in checks:
                    db.add(LeadVerification(
                        lead_id=row.id,
                        kind=check["kind"],
                        status=check["status"],
                        provider=check.get("provider", "local-syntax"),
                        confidence=float(check.get("confidence") or 0.0),
                        raw=check.get("raw"),
                    ))
                    verification_count += 1
                saved += 1
            if saved != provenance_count:
                raise RuntimeError("provenance completeness check failed")
        except Exception as exc:
            log.exception("job %s lead persistence failed", job.id)
            db.rollback()
            job = db.get(Job, job_id)
            if job and _job_owned(db, job, lease_token):
                _fail_job(db, job, str(exc)[:2000])
                quota.refund_credits(org.id, reserved, f"job {job.id} persistence failed", db, job_id=job.id)
            return

        job = db.get(Job, job_id)
        if not job or not _job_owned(db, job, lease_token):
            db.rollback()
            return

        used = min(reserved, saved)
        unused = max(0, reserved - used)
        if unused:
            quota.refund_credits(org.id, unused, f"job {job.id} unused", db, job_id=job.id)

        job.locked_at = None
        job.lease_token = None
        job.heartbeat_at = None
        summary["delivered"] = saved
        summary["credits_used"] = used
        summary["provenance_count"] = provenance_count
        summary["verification_count"] = verification_count
        _done_job(db, job, summary)
        try:
            webhooks.enqueue_event(
                db,
                org.id,
                "job.completed",
                {
                    "job_id": job.id,
                    "search_id": job.search_id,
                    "org_id": org.id,
                    "delivered": saved,
                    "credits_used": used,
                    "duration_ms": summary.get("duration_ms"),
                    # Phase 6 — weekly fresh-lead delivery payload.
                    "fresh_leads": saved,
                    "provenance_count": provenance_count,
                    "verification_count": verification_count,
                    "schedule_cron": search.schedule_cron if search else None,
                    "delivery_targets": ["webhook", "crm"],
                },
            )
            db.commit()
        except Exception as exc:  # noqa: BLE001
            log.warning("webhook enqueue failed for job %s: %s", job.id, exc)
            db.rollback()
        log.info("job %s done: %s", job.id, summary)
    finally:
        observability.job_id_var.reset(_job_token)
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
    global _last_db_error_log
    db = SessionLocal()
    try:
        recovered = _recover_stale(db)
        if recovered:
            log.info("recovered %s stale jobs", recovered)
        job = _claim_job(db)
        enqueue_saved_searches(db)
        if job:
            process_job(job.id)
        try:
            asyncio.run(webhooks.deliver_pending(db))
        except Exception as exc:  # noqa: BLE001
            log.warning("webhook delivery failed: %s", exc)
        if _last_db_error_log:
            log.info("database reachable again; worker resumed")
            _last_db_error_log = 0.0
    except OperationalError as exc:
        # A stopped database is an environment problem, not a job bug. Log one
        # concise line per cooldown window instead of a full traceback every poll.
        now = time.monotonic()
        if now - _last_db_error_log >= DB_ERROR_COOLDOWN_SECONDS:
            lines = str(exc).strip().splitlines()
            log.error(
                "database unreachable (%s); worker will retry",
                lines[0] if lines else type(exc).__name__,
            )
            _last_db_error_log = now
    except Exception as exc:  # noqa: BLE001
        log.exception("worker loop error: %s", exc)
    finally:
        db.close()


def run_forever(stop_event=None) -> None:
    """Run the worker until `stop_event` is set (or forever if omitted)."""
    privacy.configure_log_redaction()
    observability.configure_json_logging()
    observability.init_sentry()
    log.info("LeadForge worker starting")
    while stop_event is None or not stop_event.is_set():
        poll_once()
        if stop_event is None:
            time.sleep(POLL_INTERVAL)
        elif stop_event.wait(POLL_INTERVAL):
            break
    log.info("LeadForge worker stopped")


if __name__ == "__main__":  # pragma: no cover - process entrypoint
    run_forever()
