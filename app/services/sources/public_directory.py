from __future__ import annotations

import logging

import httpx

from app.services.sources.base import RawLead, Source

log = logging.getLogger("leadforge.sources.public_directory")


class PublicDirectorySource(Source):
    """No-key fallback using OpenStreetMap Nominatim's public search API."""

    name = "public_directory"
    pro_only = False

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    async def search(self, filters: dict, limit: int, client=None) -> list[RawLead]:
        self.last_error = None
        keywords = filters.get("keywords") or []
        locations = filters.get("locations") or []
        query = (" ".join(keywords) + " " + " ".join(locations)).strip()
        if not query:
            return []
        url = f"{self.base_url}/search"
        params = {"q": query, "format": "jsonv2", "limit": min(max(int(limit), 1), 20)}
        headers = {"User-Agent": "LeadForge/1.0 (public-directory)"}
        try:
            if client is not None:
                resp = await client.get(url, params=params, headers=headers, timeout=15)
            else:
                async with httpx.AsyncClient(timeout=15, headers=headers) as local:
                    resp = await local.get(url, params=params)
            resp.raise_for_status()
            rows = resp.json() or []
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc)
            log.warning("public directory search failed: %s", exc)
            return []

        leads: list[RawLead] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            leads.append({
                "name": row.get("name") or row.get("display_name"),
                "title": None,
                "company": row.get("name"),
                "email": None,
                "linkedin_url": row.get("linkedin_url"),
                "location": row.get("display_name"),
                "source": "public_directory",
                "raw": row,
            })
        return leads[:limit]


class WikidataDirectorySource(Source):
    """No-key fallback that finds named entities through Wikidata SPARQL."""

    name = "wikidata"
    pro_only = False

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    async def search(self, filters: dict, limit: int, client=None) -> list[RawLead]:
        self.last_error = None
        keywords = filters.get("keywords") or []
        locations = filters.get("locations") or []
        term = (" ".join(keywords) + " " + " ".join(locations)).strip()
        if not term:
            return []
        safe = term.replace("\\", "\\\\").replace('"', '\\"')[:120]
        cap = min(max(int(limit), 1), 20)
        query = f'''SELECT ?item ?itemLabel ?website WHERE {{
  ?item rdfs:label ?label .
  FILTER(LANG(?label) = "en")
  FILTER(CONTAINS(LCASE(STR(?label)), LCASE("{safe}")))
  OPTIONAL {{ ?item wdt:P856 ?website }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
}} LIMIT {cap}'''
        url = f"{self.base_url}/sparql"
        params = {"query": query, "format": "json"}
        headers = {"User-Agent": "LeadForge/1.0 (wikidata-directory)"}
        try:
            if client is not None:
                resp = await client.get(url, params=params, headers=headers, timeout=20)
            else:
                async with httpx.AsyncClient(timeout=20, headers=headers) as local:
                    resp = await local.get(url, params=params)
            resp.raise_for_status()
            rows = (resp.json() or {}).get("results", {}).get("bindings", [])
        except Exception as exc:  # noqa: BLE001
            self._record_error(exc)
            log.warning("wikidata directory search failed: %s", exc)
            return []

        leads: list[RawLead] = []
        for row in rows:
            label = (row.get("itemLabel") or {}).get("value")
            if not label:
                continue
            website = (row.get("website") or {}).get("value")
            leads.append({
                "name": label,
                "title": None,
                "company": label,
                "email": None,
                "linkedin_url": None,
                "location": " ".join(filters.get("locations", [])) or None,
                "source": "wikidata",
                "raw": {"website": website, "item": (row.get("item") or {}).get("value")},
            })
        return leads[:limit]
