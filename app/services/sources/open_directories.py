"""Additional no-key public directory lead sources.

Overpass (OpenStreetMap objects) and GLEIF (legal entity records) need no API
keys. Both fail soft so a slow public endpoint never blocks a sourcing job.
"""

from __future__ import annotations

import logging
import re

import httpx

from app.services.sources.base import RawLead, Source

log = logging.getLogger("leadforge.sources.open_directories")


def _terms(filters: dict) -> str:
    return " ".join(
        [*(filters.get("keywords") or []), *(filters.get("locations") or [])]
    ).strip()


def _safe_term(value: str, limit: int = 80) -> str:
    return re.sub(r"[^a-zA-Z0-9 ]", " ", value)[:limit].strip()


class OverpassDirectorySource(Source):
    """Find named local businesses through the public Overpass API."""

    name = "overpass"
    pro_only = False

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    async def search(self, filters: dict, limit: int, client=None) -> list[RawLead]:
        self.last_error = None
        term = _safe_term(_terms(filters))
        if not term:
            return []
        cap = min(max(int(limit), 1), 20)
        query = f'[out:json][timeout:15];nwr["name"~"{term}",i];out {cap};'
        url = f"{self.base_url}/interpreter"
        headers = {"User-Agent": "LeadForge/1.0 (overpass-directory)"}
        try:
            if client is not None:
                resp = await client.get(url, params={"data": query}, headers=headers, timeout=20)
            else:
                async with httpx.AsyncClient(timeout=20, headers=headers) as local:
                    resp = await local.get(url, params={"data": query})
            resp.raise_for_status()
            rows = (resp.json() or {}).get("elements", [])
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc)
            log.warning("overpass directory search failed: %s", exc)
            return []

        leads: list[RawLead] = []
        for row in rows:
            tags = row.get("tags") or {}
            name = tags.get("name")
            if not name:
                continue
            leads.append({
                "name": name,
                "title": None,
                "company": name,
                "domain": None,
                "email": None,
                "phone": tags.get("phone") or tags.get("contact:phone"),
                "location": ", ".join(
                    part for part in (
                        tags.get("addr:city"), tags.get("addr:state"), tags.get("addr:country")
                    ) if part
                ) or None,
                "source": "overpass",
                "raw": {"tags": tags, "id": row.get("id")},
            })
        return leads[:limit]


class GLEIFDirectorySource(Source):
    """Find verified organisations through GLEIF's open LEI directory."""

    name = "gleif"
    pro_only = False

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    async def search(self, filters: dict, limit: int, client=None) -> list[RawLead]:
        self.last_error = None
        term = _safe_term(_terms(filters))
        if not term:
            return []
        cap = min(max(int(limit), 1), 20)
        url = f"{self.base_url}/lei-records"
        params = {"filter[entity.legalName]": term, "page[size]": cap}
        headers = {"User-Agent": "LeadForge/1.0 (gleif-directory)"}
        try:
            if client is not None:
                resp = await client.get(url, params=params, headers=headers, timeout=20)
            else:
                async with httpx.AsyncClient(timeout=20, headers=headers) as local:
                    resp = await local.get(url, params=params)
            resp.raise_for_status()
            rows = (resp.json() or {}).get("data", [])
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc)
            log.warning("GLEIF directory search failed: %s", exc)
            return []

        leads: list[RawLead] = []
        for row in rows:
            attributes = row.get("attributes") or {}
            entity = attributes.get("entity") or {}
            legal_name = (entity.get("legalName") or {}).get("name")
            if not legal_name:
                continue
            address = entity.get("legalAddress") or {}
            leads.append({
                "name": legal_name,
                "title": None,
                "company": legal_name,
                "domain": None,
                "email": None,
                "location": ", ".join(
                    part for part in (address.get("city"), address.get("country")) if part
                ) or None,
                "source": "gleif",
                "raw": {"lei": row.get("id"), "entity": entity},
            })
        return leads[:limit]
