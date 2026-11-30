from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

import httpx

from app.config import settings
from app.services.domain_cache import DomainCache
from app.services.http import gather_limited
from app.services.sources.base import RawLead

log = logging.getLogger("leadforge.services.enrich")

COST_PER_HIT_USD = {"apollo": 0.002, "hunter": 0.01, "skrapp": 0.01}
COST_PER_MISS_USD = 0.001


def _norm_email(v: Any) -> str | None:
    if not v:
        return None
    v = str(v).strip()
    return v or None


async def _apollo_email(api_key: str, domain: str, client=None) -> str | None:
    if not domain or not api_key:
        return None
    url = "https://api.apollo.io/v1/people/match"
    params = {"api_key": api_key, "domain": domain}
    try:
        if client is not None:
            resp = await client.get(url, params=params, timeout=15)
        else:
            async with httpx.AsyncClient(timeout=15) as local:
                resp = await local.get(url, params=params)
        if resp.status_code != 200:
            return None
        data = resp.json() or {}
        return _norm_email(data.get("email"))
    except Exception as exc:  # noqa: BLE001
        log.debug("apollo enrich failed: %s", exc)
        return None


async def _hunter_email(api_key: str, domain: str, client=None) -> str | None:
    if not domain or not api_key:
        return None
    url = "https://api.hunter.io/v2/domain-search"
    params = {"domain": domain, "api_key": api_key}
    try:
        if client is not None:
            resp = await client.get(url, params=params, timeout=15)
        else:
            async with httpx.AsyncClient(timeout=15) as local:
                resp = await local.get(url, params=params)
        if resp.status_code != 200:
            return None
        data = resp.json() or {}
        emails = (data.get("data") or {}).get("emails") or []
        if emails:
            return _norm_email(emails[0].get("value"))
        return None
    except Exception as exc:  # noqa: BLE001
        log.debug("hunter enrich failed: %s", exc)
        return None


async def _skrapp_email(api_key: str, domain: str, name: str | None = None, client=None) -> str | None:
    """Query Skrapp email finder when both API key and domain are available."""
    if not domain or not api_key:
        return None
    parts = (name or "").strip().split()
    params: dict[str, str] = {"domain": domain}
    if parts:
        params["firstName"] = parts[0]
        if len(parts) > 1:
            params["lastName"] = " ".join(parts[1:])
    url = "https://api.skrapp.io/api/v2/find"
    headers = {"X-Access-Key": api_key, "Accept": "application/json"}
    try:
        if client is not None:
            resp = await client.get(url, params=params, headers=headers, timeout=15)
        else:
            async with httpx.AsyncClient(timeout=15) as local:
                resp = await local.get(url, params=params, headers=headers)
        if resp.status_code != 200:
            return None
        data = resp.json() or {}
        return _norm_email(data.get("email") or (data.get("data") or {}).get("email"))
    except Exception as exc:  # noqa: BLE001
        log.debug("skrapp enrich failed: %s", exc)
        return None


def _cache_key(domain: str, name: str | None, keys: dict[str, str | None]) -> str:
    fingerprints = {
        key: hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()[:12]
        for key, value in keys.items()
    }
    payload = json.dumps(
        {"domain": (domain or "").lower(), "name": (name or "").lower(), "keys": fingerprints},
        sort_keys=True,
        separators=(",", ":"),
    )
    return "email:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def _find_email(
    domain: str,
    name: str | None,
    keys: dict[str, str | None],
    client=None,
) -> tuple[str | None, str | None, float]:
    """Waterfall: Apollo -> Hunter -> Skrapp. Stop at first hit."""
    steps = (
        ("apollo", lambda: _apollo_email(keys.get("apollo") or "", domain, client)),
        ("hunter", lambda: _hunter_email(keys.get("hunter") or "", domain, client)),
        ("skrapp", lambda: _skrapp_email(keys.get("skrapp") or "", domain, name, client)),
    )
    for provider, call in steps:
        if not keys.get(provider):
            continue
        email = await call()
        if email:
            return email, provider, COST_PER_HIT_USD.get(provider, 0.0)
    return None, None, COST_PER_MISS_USD


async def enrich_lead(
    lead: RawLead,
    keys: dict[str, str | None],
    *,
    client=None,
    cache: DomainCache | None = None,
) -> RawLead:
    lead = dict(lead)
    domain = str(lead.get("domain") or "").strip()
    if lead.get("email"):
        lead["email_status"] = lead.get("email_status") or "found"
        return lead
    if not domain:
        lead["email_status"] = lead.get("email_status") or "not_found"
        return lead

    key = _cache_key(domain, lead.get("name"), keys)
    if cache is not None:
        email, source, cost = await cache.get_or_set(
            key, lambda: _find_email(domain, lead.get("name"), keys, client)
        )
    else:
        email, source, cost = await _find_email(domain, lead.get("name"), keys, client)

    if email:
        lead["email"] = email
        lead["email_status"] = "found"
        lead["enrichment_source"] = source
    else:
        lead["email_status"] = lead.get("email_status") or "not_found"
    lead["_enrichment_cost_usd"] = cost
    return lead


async def enrich_batch(
    leads: list[RawLead],
    keys: dict[str, str | None],
    *,
    client=None,
    cache: DomainCache | None = None,
    concurrency: int | None = None,
) -> list[RawLead]:
    limit = concurrency if concurrency is not None else settings.ENRICH_CONCURRENCY
    return await gather_limited(
        leads,
        lambda lead: enrich_lead(lead, keys, client=client, cache=cache),
        limit=limit,
        return_exceptions=False,
    )
