"""Canonical query, location and region normalization for sourcing plans."""
from __future__ import annotations

import re
from typing import Any

_REGION_ALIASES: dict[str, str] = {
    "india": "india", "indian": "india", "bharat": "india", "bangalore": "india",
    "bengaluru": "india", "mumbai": "india", "delhi": "india", "hyderabad": "india",
    "european union": "eu", "europe": "eu", "eu": "eu", "germany": "eu",
    "france": "eu", "netherlands": "eu", "spain": "eu", "italy": "eu",
    "united kingdom": "uk", "uk": "uk", "britain": "uk", "england": "uk", "london": "uk",
    "united states": "us", "usa": "us", "us": "us", "america": "us", "new york": "us",
    "san francisco": "us", "canada": "canada", "toronto": "canada",
    "australia": "australia", "sydney": "australia",
    "singapore": "sea", "malaysia": "sea", "indonesia": "sea", "vietnam": "sea",
    "uae": "mena", "dubai": "mena", "saudi arabia": "mena", "israel": "mena",
    "brazil": "latam", "mexico": "latam", "argentina": "latam",
}
_STOP_WORDS = {
    "a", "an", "and", "are", "for", "from", "in", "into", "of", "on", "or", "the",
    "with", "find", "get", "need", "want", "show", "me", "jinke", "ke", "ki", "ka",
    "startup", "startups", "company", "companies", "lead", "leads",
}


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s@.\-+]", " ", str(value or ""))).strip()


def normalize_region(value: Any) -> str:
    text = _clean(value).lower()
    if not text:
        return "global"
    for alias in sorted(_REGION_ALIASES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(alias)}\b", text):
            return _REGION_ALIASES[alias]
    return "global"


def normalize_terms(value: Any) -> list[str]:
    text = _clean(value).lower()
    out: list[str] = []
    for token in text.split(" "):
        token = token.strip(".-")
        if len(token) < 2 or token in _STOP_WORDS or token in out:
            continue
        out.append(token)
    return out


def normalize_locations(values: Any) -> list[str]:
    if isinstance(values, str):
        values = [values]
    out: list[str] = []
    for value in values or []:
        cleaned = _clean(value)
        if cleaned and cleaned.lower() not in {item.lower() for item in out}:
            out.append(cleaned)
    return out


def normalize_query(query: str) -> dict[str, Any]:
    """Return normalized keywords, locations, region and query string."""
    keywords = normalize_terms(query)
    region = normalize_region(query)
    normalized_query = " ".join(keywords)
    return {
        "keywords": keywords,
        "locations": [],
        "region": region,
        "normalized_query": normalized_query,
    }
