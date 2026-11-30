"""Shared helpers for guided lead search building, job progress, and lead filtering."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Job, Lead, ProviderConfig, Search, User
from app.services import signals
from app.services.provider_vault import is_lead_provider, provider_view


def compose_search_query(
    query: str = "",
    *,
    role: str = "",
    location: str = "",
    industry: str = "",
    company_size: str = "",
) -> tuple[str, dict[str, str]]:
    """Combine a free-text query with optional guided search criteria."""
    clean_query = (query or "").strip()
    structured = {
        k: v.strip()
        for k, v in {
            "role": role or "",
            "location": location or "",
            "industry": industry or "",
            "company_size": company_size or "",
        }.items()
        if (v or "").strip()
    }

    if not clean_query and structured:
        parts: list[str] = []
        if structured.get("role"):
            parts.append(structured["role"])
        else:
            parts.append("Decision makers")
        if structured.get("industry"):
            parts.append(f"in {structured['industry']} companies")
        if structured.get("company_size"):
            parts.append(f"({structured['company_size']} employees)")
        if structured.get("location"):
            parts.append(f"located in {structured['location']}")
        clean_query = " ".join(parts).strip()

    return clean_query, structured


def active_source_summary(db: Session) -> dict[str, Any]:
    """Return non-secret readiness stats for enabled lead discovery/enrichment sources."""
    rows = db.query(ProviderConfig).order_by(ProviderConfig.id).all()
    lead_views = [provider_view(row) for row in rows if is_lead_provider(row)]
    ready = [v for v in lead_views if v["is_ready"]]
    discovery = [v for v in ready if v["kind"] in {"source", "custom"} or v["is_public"]]
    enrichment = [v for v in ready if v["kind"] == "enrichment"]
    return {
        "total": len(lead_views),
        "ready_count": len(ready),
        "ready_names": [v["name"] for v in ready],
        "discovery_names": [v["name"] for v in discovery],
        "enrichment_names": [v["name"] for v in enrichment],
    }


def apply_lead_filters(
    query,
    *,
    q: str | None = None,
    org_id: int | None = None,
    search_id: int | None = None,
    tier: str | None = None,
    status: str | None = None,
    source: str | None = None,
    sort: str = "score",
):
    """Apply uniform filtering and sorting to a SQLAlchemy Lead query."""
    if org_id is not None:
        query = query.filter(Lead.org_id == org_id)
    if search_id is not None:
        query = query.filter(Lead.search_id == search_id)
    clean_q = (q or "").strip()
    if clean_q:
        like = f"%{clean_q}%"
        query = query.filter(
            Lead.name.ilike(like)
            | Lead.company.ilike(like)
            | Lead.email.ilike(like)
            | Lead.title.ilike(like)
            | Lead.domain.ilike(like)
            | Lead.location.ilike(like)
        )
    if tier:
        query = query.filter(Lead.tier == tier)
    if status:
        query = query.filter(Lead.status == status)
    if source:
        query = query.filter(Lead.source == source)

    if sort == "date":
        return query.order_by(Lead.created_at.desc())
    return query.order_by(Lead.score.desc().nullslast(), Lead.created_at.desc())


def lead_export_rows(
    leads: list[Lead],
    db: Session | None = None,
    signal_addon: bool = False,
) -> list[dict[str, Any]]:
    """Serialize Lead rows with provenance, optionally with signal add-on fields."""
    meta = signals.lead_signal_map(db, leads) if db is not None else {}
    rows: list[dict[str, Any]] = []
    for l in leads:
        facts = meta.get(l.id, {})
        row: dict[str, Any] = {
            "name": l.name,
            "title": l.title,
            "company": l.company,
            "domain": l.domain,
            "email": l.email,
            "email_status": l.email_status,
            "phone": l.phone,
            "linkedin_url": l.linkedin_url,
            "location": l.location,
            "source": l.source,
            "score": l.score,
            "tier": l.tier,
            "pain_point": l.pain_point,
            "reason": l.reason,
            "opener": l.opener,
            "status": l.status,
            "created_at": str(l.created_at),
            "source_key": facts.get("source_key"),
            "source_type": facts.get("source_type"),
            "source_url": facts.get("source_url"),
            "query_hash": facts.get("query_hash"),
            "captured_at": facts.get("captured_at", ""),
        }
        if signal_addon:
            row.update({
                "verified_fields": facts.get("verified_fields", 0),
                "signal_label": facts.get("signal_label", "unverified"),
                "signal_age_days": facts.get("signal_age_days"),
            })
        rows.append(row)
    return rows


def job_status_context(db: Session, job: Job) -> dict[str, Any]:
    """Compute step state and delivered leads preview for a job status card."""
    st = job.status.value if hasattr(job.status, "value") else str(job.status)
    is_done = st == "done"
    is_failed = st == "failed"
    is_running = st == "running"
    summary = dict(job.result_summary or {})

    if is_done:
        step_num = 6
    elif is_running:
        if summary.get("deduplicated", 0) > 0:
            step_num = 5
        elif summary.get("collected", 0) > 0:
            step_num = 3
        else:
            step_num = 2
    elif is_failed:
        step_num = 0
    else:
        step_num = 1

    search = db.get(Search, job.search_id) if job.search_id else None
    creator = db.get(User, search.user_id) if (search and search.user_id) else None

    delivered_leads: list[Lead] = []
    delivered_count = int(summary.get("delivered") or 0)
    if job.search_id:
        lead_q = db.query(Lead).filter(Lead.org_id == job.org_id, Lead.search_id == job.search_id)
        db_count = lead_q.count()
        if db_count or is_done:
            delivered_count = db_count
        if is_done and db_count:
            delivered_leads = (
                lead_q.order_by(Lead.score.desc().nullslast(), Lead.created_at.desc())
                .limit(20)
                .all()
            )

    return {
        "search": search,
        "creator": creator,
        "summary": summary,
        "step_num": step_num,
        "is_done": is_done,
        "is_failed": is_failed,
        "is_running": is_running,
        "delivered_leads": delivered_leads,
        "delivered_count": delivered_count,
    }


def search_lead_counts(db: Session, search_ids: list[int]) -> dict[int, int]:
    """Return {search_id: saved_lead_count} for a list of searches."""
    if not search_ids:
        return {}
    rows = (
        db.query(Lead.search_id, func.count(Lead.id))
        .filter(Lead.search_id.in_(search_ids))
        .group_by(Lead.search_id)
        .all()
    )
    return {int(sid): int(cnt) for sid, cnt in rows if sid is not None}
