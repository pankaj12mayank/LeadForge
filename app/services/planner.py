from __future__ import annotations

import re

from app.schemas.lead_plan import LeadPlan
from app.services import cost, query_normalize
from app.services.llm import call_json_with_failover

PRO_SOURCE_NAMES = {"places"}


def _rule_based(query: str) -> LeadPlan:
    q = query.lower()
    sources = ["apollo", "websearch"]
    locations = re.findall(r"\b(in|at|near|for)\s+([a-zA-Z\s]+?)(?:\b(?:jinke|who|that|with)|$)", q)
    location = locations[0][1].strip() if locations else ""
    keywords = [w for w in re.split(r"[,\s]+", q) if len(w) > 3]
    return LeadPlan(
        sources=sources,
        filters={"keywords": keywords[:8], "locations": [location] if location else []},
        target_count=10,
        notes="rule-based fallback",
    )


def _finalize(plan: LeadPlan, query: str) -> LeadPlan:
    normalized = query_normalize.normalize_query(query)
    region = query_normalize.normalize_region(plan.region)
    if region == "global":
        region = normalized["region"]
    locations = query_normalize.normalize_locations(plan.filters.get("locations"))
    keywords = query_normalize.normalize_terms(plan.filters.get("keywords") or normalized["keywords"])
    plan.filters["keywords"] = keywords
    plan.filters["locations"] = locations
    plan.region = region
    plan.normalized_query = normalized["normalized_query"]
    plan.normalized_locations = locations
    return plan


async def plan_query(query: str, *, features: dict | None = None, db=None) -> LeadPlan:
    features = features or {}
    allowed = set(features.get("sources", ["apollo", "websearch"]))
    system = (
        "You are a lead-sourcing planner. Convert the user's natural-language query into a strict JSON plan. "
        'Keys: sources (list of "apollo"|"websearch"|"places"), region (canonical region or global), '
        "filters {titles, locations, employee_range, keywords, industries}, target_count (1-500), notes. "
        "Output ONLY JSON."
    )
    # The planner uses the same rotated/failing-over AI pool as scoring. Jobs
    # pass their db session so a vault-configured provider wins over legacy
    # .env settings.
    result = None
    plan: LeadPlan | None = None
    try:
        result = await call_json_with_failover(system, query, LeadPlan, db=db)
        plan = result.obj
    except Exception:  # noqa: BLE001
        plan = None
    if plan is None:
        plan = _rule_based(query)

    if result is not None and db is not None:
        cost.record_cost(
            db,
            provider=result.provider or "ai",
            operation="plan_query",
            cost_usd=result.cost_usd,
            org_id=features.get("org_id"),
            job_id=features.get("job_id"),
            units=max(1, int(result.tokens or 1)),
            success=result.obj is not None,
            latency_ms=None,
        )

    plan = _finalize(plan, query)

    # Drop pro-only sources for non-pro plans.
    plan.sources = [s for s in plan.sources if s in allowed or s not in PRO_SOURCE_NAMES]
    if not plan.sources:
        plan.sources = ["websearch"] if "websearch" in allowed else ["apollo"]
    return plan
