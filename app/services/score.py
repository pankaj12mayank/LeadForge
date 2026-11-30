from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.config import settings
from app.services import cost
from app.services.http import gather_limited
from app.services.llm import call_json_with_failover
from app.services.provider_vault import ai_provider_candidates


class LeadScore(BaseModel):
    score: int = Field(ge=0, le=100)
    tier: str = Field(pattern="^(hot|warm|cold)$")
    pain_point: str | None = None
    reason: str
    opener: str | None = None


LEADERSHIP_KEYWORDS = {"founder", "ceo", "cto", "director", "head", "owner", "partner", "vp", "president"}


def _rule_score(lead: dict, is_pro: bool) -> dict:
    name = str(lead.get("name") or "")
    title = str(lead.get("title") or "")
    company = str(lead.get("company") or "")
    email = bool(lead.get("email"))
    linkedin = bool(lead.get("linkedin_url"))
    text = f"{name} {title} {company}".lower()
    score = 0
    if email:
        score += 30
    if linkedin:
        score += 20
    if any(k in text for k in LEADERSHIP_KEYWORDS):
        score += 30
    if title:
        score += 10
    if company:
        score += 10
    score = min(score, 100)
    tier = "hot" if score >= 80 else ("warm" if score >= 50 else "cold")
    reason = f"Score {score}: {'email found; ' if email else ''}{'LinkedIn profile; ' if linkedin else ''}{'senior title' if any(k in text for k in LEADERSHIP_KEYWORDS) else ''}".strip()
    opener = (
        f"Hi {name.split(' ')[0] if name else 'there'}, I saw {company} and thought..."
        if (is_pro and name and company)
        else None
    )
    return {"score": score, "tier": tier, "pain_point": None, "reason": reason or "rule-based score", "opener": opener}


async def score_leads(
    leads: list[dict[str, Any]],
    *,
    is_pro: bool,
    llm_provider=None,
    db=None,
    org_id: int | None = None,
    job_id: int | None = None,
    concurrency: int | None = None,
) -> list[dict[str, Any]]:
    # Scoring and planning share the same rotated, failing-over AI pool.
    if db is not None:
        candidates: list[object] = list(ai_provider_candidates(db))
    else:
        provider = llm_provider or settings.LLM_PROVIDER
        if not isinstance(provider, str) and not (provider.enabled and provider.configured):
            provider = "none"
        candidates = [provider]
    has_ai = any(
        not isinstance(item, str) and getattr(item, "kind", "") in {"llm", "ai"}
        or isinstance(item, str) and item in {"openai", "ollama"}
        for item in candidates
    )
    if not has_ai:
        return [dict(lead, **_rule_score(lead, is_pro)) for lead in leads]

    system = (
        "Score a sales lead 0-100. Return JSON: {score:int 0-100, tier:'hot'|'warm'|'cold', "
        "pain_point:string|null, reason:string, opener:string|null}. "
        "Higher for decision-makers with email/LinkedIn. Output ONLY JSON."
    )

    async def score_one(lead: dict[str, Any]) -> dict[str, Any]:
        merged = dict(lead)
        try:
            user = f"Lead: {lead}"
            result = await call_json_with_failover(system, user, LeadScore, providers=candidates)
            obj = result.obj or LeadScore(score=50, tier="warm", pain_point=None, reason="llm score", opener=None)
            if not is_pro:
                obj.opener = None
            merged.update(obj.model_dump())
            if db is not None:
                cost.record_cost(
                    db,
                    provider=result.provider or "ai",
                    operation="score_leads",
                    cost_usd=result.cost_usd,
                    org_id=org_id,
                    job_id=job_id,
                    units=max(1, int(result.tokens or 1)),
                    success=result.obj is not None,
                )
        except Exception as exc:  # noqa: BLE001
            merged.update(_rule_score(lead, is_pro))
            merged["reason"] = f"llm fallback: {exc}"
        return merged

    limit = concurrency if concurrency is not None else settings.LLM_CONCURRENCY
    return await gather_limited(leads, score_one, limit=limit, return_exceptions=False)
