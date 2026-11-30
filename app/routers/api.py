from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.auth.api_key import ApiKeyContext, require_api_key
from app.config import settings
from app.db import get_db
from app.models import Job, JobStatus, Lead, Organization, Search
from app.schemas.api import (
    ErrorResponse, LeadItem, LeadListResponse, SearchCreateRequest, SearchCreatedResponse,
)
from app.services import billing_state, quota, rate_limit
from app.services.search_utils import compose_search_query

router = APIRouter()

ALLOWED_SCHEDULES = {"0 9 * * *", "0 9 * * 1"}
_JOB_LIMIT_RESPONSES = {
    401: {"model": ErrorResponse, "description": "Missing, invalid or revoked API key"},
    402: {"model": ErrorResponse, "description": "Insufficient credits"},
    403: {"model": ErrorResponse, "description": "Plan or billing state does not allow API searches"},
    422: {"model": ErrorResponse, "description": "Invalid request"},
    429: {
        "model": ErrorResponse,
        "description": "Job rate limit exceeded",
        "headers": {
            "Retry-After": {
                "description": "Seconds until the next job is allowed",
                "schema": {"type": "integer"},
            }
        },
    },
}


@router.post(
    "/api/v1/searches",
    response_model=SearchCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_JOB_LIMIT_RESPONSES,
    tags=["searches"],
    summary="Create a lead search job",
)
def api_create_search(
    payload: SearchCreateRequest,
    ctx: ApiKeyContext = Depends(require_api_key),
    db: Session = Depends(get_db),
):
    final_query, structured = compose_search_query(
        payload.query,
        role=payload.role,
        location=payload.location,
        industry=payload.industry,
        company_size=payload.company_size,
    )
    if not final_query.strip():
        raise HTTPException(status_code=422, detail="Query is required")

    target_count = max(1, min(int(payload.target_count), 500))
    allowed, retry = rate_limit.rate_limit_state(
        db, f"jobs:org:{ctx.org_id}", settings.RATE_LIMIT_JOBS_PER_HOUR
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Job rate limit exceeded",
            headers={"Retry-After": str(retry)},
        )

    if not billing_state.is_active(ctx.org_id, db):
        raise HTTPException(status_code=403, detail="Subscription is not active")
    if not quota.has_credits(ctx.org_id, target_count, db):
        raise HTTPException(status_code=402, detail="Insufficient credits")

    cron_val = None
    if payload.is_saved:
        cron_val = (payload.schedule_cron or "0 9 * * *").strip()
        if cron_val not in ALLOWED_SCHEDULES:
            raise HTTPException(status_code=422, detail="Unsupported schedule")

    org = db.get(Organization, ctx.org_id)
    actor_id = ctx.user_id or (org.owner_id if org else None)
    if not actor_id:
        raise HTTPException(status_code=403, detail="API key has no usable owner")

    search = Search(
        org_id=ctx.org_id,
        user_id=actor_id,
        query=final_query,
        plan_json=structured or None,
        is_saved=bool(payload.is_saved),
        schedule_cron=cron_val,
    )
    db.add(search)
    db.flush()
    job = Job(
        org_id=ctx.org_id,
        search_id=search.id,
        type="saved_search" if payload.is_saved else "search",
        status=JobStatus.queued,
        run_after=datetime.now(timezone.utc),
        result_summary={"target_count": target_count, "query": final_query},
    )
    db.add(job)
    db.commit()
    return {
        "search_id": search.id,
        "job_id": job.id,
        "org_id": ctx.org_id,
        "status": "queued",
        "target_count": target_count,
        "query": final_query,
    }


@router.get(
    "/api/v1/leads",
    response_model=LeadListResponse,
    responses={401: {"model": ErrorResponse, "description": "Invalid API key"}},
    tags=["leads"],
    summary="List recent leads for the key's organization",
)
def api_list_leads(
    ctx: ApiKeyContext = Depends(require_api_key),
    db: Session = Depends(get_db),
):
    leads = (
        db.query(Lead)
        .filter(Lead.org_id == ctx.org_id)
        .order_by(Lead.created_at.desc())
        .limit(50)
        .all()
    )
    return {
        "leads": [
            LeadItem(
                id=lead.id,
                name=lead.name,
                company=lead.company,
                email=lead.email,
                score=lead.score,
                tier=lead.tier,
                status=lead.status,
            )
            for lead in leads
        ]
    }
