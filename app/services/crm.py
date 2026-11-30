"""Starter outbound CRM adapters for lead delivery.

Adapters are intentionally small and dependency-injected with an httpx client so
tests and future provider-specific code can replace transport without touching
the dispatch contract.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import settings

log = logging.getLogger("leadforge.crm")


@dataclass(frozen=True)
class CrmResult:
    ok: bool
    status_code: int | None = None
    error: str | None = None


def crm_payload(lead: dict[str, Any]) -> dict[str, Any]:
    """Map a LeadForge lead row into a provider-neutral contact payload."""
    parts = str(lead.get("name") or "").split()
    return {
        "email": lead.get("email"),
        "firstname": parts[0] if parts else "",
        "lastname": " ".join(parts[1:]) if len(parts) > 1 else "",
        "company": lead.get("company"),
        "title": lead.get("title"),
        "domain": lead.get("domain"),
        "phone": lead.get("phone"),
        "linkedin_url": lead.get("linkedin_url"),
        "score": lead.get("score"),
        "source": lead.get("source"),
    }


def _result(resp: httpx.Response) -> CrmResult:
    return CrmResult(ok=resp.status_code < 300, status_code=resp.status_code)


async def _send_webhook(
    client: httpx.AsyncClient, endpoint: str, token: str | None, leads: list[dict[str, Any]]
) -> CrmResult:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return _result(await client.post(endpoint, json={"leads": leads}, headers=headers))


async def _send_hubspot(
    client: httpx.AsyncClient, endpoint: str, token: str | None, leads: list[dict[str, Any]]
) -> CrmResult:
    url = endpoint.rstrip("/") + "/crm/v3/objects/contacts/batch/upsert"
    headers = {"Authorization": f"Bearer {token or ''}", "Content-Type": "application/json"}
    inputs = [{"properties": {k: v for k, v in lead.items() if v not in (None, "")}} for lead in leads]
    return _result(await client.post(url, json={"inputs": inputs}, headers=headers))


async def _send_salesforce(
    client: httpx.AsyncClient, endpoint: str, token: str | None, leads: list[dict[str, Any]]
) -> CrmResult:
    url = endpoint.rstrip("/") + "/services/data/v59.0/sobjects/Lead"
    headers = {"Authorization": f"Bearer {token or ''}", "Content-Type": "application/json"}
    result = CrmResult(ok=True)
    for lead in leads:
        result = _result(await client.post(url, json=lead, headers=headers))
        if not result.ok:
            return result
    return result


async def _send_zoho(
    client: httpx.AsyncClient, endpoint: str, token: str | None, leads: list[dict[str, Any]]
) -> CrmResult:
    headers = {"Authorization": f"Zoho-oauthtoken {token or ''}", "Content-Type": "application/json"}
    return _result(await client.post(endpoint.rstrip("/"), json={"data": leads}, headers=headers))


async def _send_pipedrive(
    client: httpx.AsyncClient, endpoint: str, token: str | None, leads: list[dict[str, Any]]
) -> CrmResult:
    url = endpoint.rstrip("/") + "/v1/persons"
    return _result(await client.post(url, json=leads, params={"api_token": token or ""}))


async def _send_leadops(
    client: httpx.AsyncClient, endpoint: str, token: str | None, leads: list[dict[str, Any]]
) -> CrmResult:
    url = (endpoint or settings.LEADOPS_URL or "").rstrip("/") + "/leads"
    headers = {"Authorization": f"Bearer {token or settings.LEADOPS_TOKEN or ''}"}
    return _result(await client.post(url, json={"leads": leads}, headers=headers))


ADAPTERS: dict[str, Callable[..., Awaitable[CrmResult]]] = {
    "webhook": _send_webhook,
    "generic": _send_webhook,
    "hubspot": _send_hubspot,
    "salesforce": _send_salesforce,
    "zoho": _send_zoho,
    "pipedrive": _send_pipedrive,
    "leadops": _send_leadops,
}

SUPPORTED_PROVIDERS = sorted(ADAPTERS)


async def push_to_crm(
    provider: str,
    endpoint: str | None,
    token: str | None,
    leads: Iterable[dict[str, Any]],
    *,
    client: httpx.AsyncClient | None = None,
) -> CrmResult:
    """Send normalized leads to a CRM starter adapter with a structured result."""
    adapter = ADAPTERS.get((provider or "").strip().lower())
    if adapter is None:
        return CrmResult(False, error="unsupported CRM provider")
    owns_client = client is None
    client = client or httpx.AsyncClient(timeout=settings.WEBHOOK_TIMEOUT)
    try:
        payloads = [crm_payload(lead) for lead in leads]
        if not payloads:
            return CrmResult(True)
        return await adapter(client, endpoint or "", token, payloads)
    except Exception as exc:  # noqa: BLE001
        log.warning("CRM push failed for %s: %s", provider, exc)
        return CrmResult(False, error=str(exc)[:500])
    finally:
        if owns_client:
            await client.aclose()
