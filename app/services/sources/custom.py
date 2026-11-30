from __future__ import annotations

import logging
from typing import Any

import httpx

from app.services.provider_tests import validate_external_url
from app.services.provider_vault import ProviderSnapshot
from app.services.sources.base import RawLead, Source

log = logging.getLogger("leadforge.sources.custom")


class CustomRESTSource(Source):
    """Generic SSRF-safe JSON lead source configured via Admin -> Lead Sources."""

    def __init__(self, snapshot: ProviderSnapshot) -> None:
        self.name = snapshot.key
        self.snapshot = snapshot

    async def search(self, filters: dict[str, Any], limit: int, client=None) -> list[RawLead]:
        ok, clean_url = validate_external_url(self.snapshot.base_url, allow_http=False)
        if not ok or not clean_url:
            log.warning("Skipping custom source %s: unsafe URL", self.name)
            return []

        cfg = self.snapshot.config or {}
        query = " ".join(
            str(filters.get(k) or "").strip()
            for k in ("query", "keywords", "industry", "location")
            if filters.get(k)
        ).strip() or "business"
        query_param = str(cfg.get("query_param") or "q")
        headers: dict[str, str] = {"Accept": "application/json", "User-Agent": "LeadForge/1.0"}
        if self.snapshot.api_key:
            auth_header = str(cfg.get("auth_header") or "Authorization")
            if auth_header.lower() == "authorization":
                headers["Authorization"] = f"Bearer {self.snapshot.api_key}"
            else:
                headers[auth_header] = self.snapshot.api_key

        try:
            params = {query_param: query, "limit": limit}
            if client is not None:
                resp = await client.get(clean_url, params=params, headers=headers, timeout=15)
            else:
                async with httpx.AsyncClient(timeout=15) as local:
                    resp = await local.get(clean_url, params=params, headers=headers)
            if resp.status_code != 200:
                return []
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("Custom source %s request failed: %s", self.name, exc)
            return []

        items = payload
        if isinstance(payload, dict):
            results_key = str(cfg.get("results_path") or "").strip()
            extracted = None
            if results_key:
                cur: Any = payload
                for part in results_key.split("."):
                    if isinstance(cur, dict) and part in cur:
                        cur = cur[part]
                    else:
                        cur = None
                        break
                if isinstance(cur, list):
                    extracted = cur
            if extracted is not None:
                items = extracted
            else:
                for fallback in ("results", "data", "leads", "items"):
                    if isinstance(payload.get(fallback), list):
                        items = payload[fallback]
                        break
        if not isinstance(items, list):
            return []

        leads: list[RawLead] = []
        for item in items[:limit]:
            if not isinstance(item, dict):
                continue
            leads.append({
                "name": item.get("name") or item.get("full_name"),
                "title": item.get("title") or item.get("role"),
                "company": item.get("company") or item.get("organization"),
                "domain": item.get("domain") or item.get("website"),
                "email": item.get("email"),
                "phone": item.get("phone"),
                "linkedin_url": item.get("linkedin_url") or item.get("linkedin"),
                "location": item.get("location") or item.get("city"),
                "source": self.name,
                "raw": item,
            })
        return leads
