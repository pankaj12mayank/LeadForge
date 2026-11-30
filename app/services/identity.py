"""Deterministic lead identity keys.

Hard identifiers (email, LinkedIn, domain+name) remain first-class. When a
public directory emits a lead without any of them, a stable synthetic key is
derived from the normalized record so the lead is not silently dropped.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_SOURCE_FIELDS = (
    "source",
    "name",
    "title",
    "company",
    "domain",
    "phone",
    "location",
    "linkedin_url",
    "email",
)


def norm(value: Any) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip().lower()
    return text or None


def norm_domain(value: Any) -> str | None:
    text = norm(value)
    if not text:
        return None
    text = re.sub(r"^https?://", "", text)
    text = re.sub(r"^www\.", "", text)
    return text.split("/", 1)[0] or None


def norm_linkedin(value: Any) -> str | None:
    text = norm(value)
    if not text:
        return None
    return text.rstrip("/") or None


def synthetic_key(lead: dict[str, Any]) -> str | None:
    """Return a stable key for leads with no hard identifier."""
    normalized: dict[str, str] = {}
    for field in _SOURCE_FIELDS:
        value = norm(lead.get(field))
        if not value:
            continue
        if field == "domain":
            value = norm_domain(value) or value
        elif field == "linkedin_url":
            value = norm_linkedin(value) or value
        normalized[field] = value
    if not normalized:
        return None
    payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return "synthetic:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def identity_parts(lead: dict[str, Any]) -> tuple[str, ...] | None:
    email = norm(lead.get("email"))
    linkedin = norm_linkedin(lead.get("linkedin_url"))
    domain = norm_domain(lead.get("domain"))
    name = norm(lead.get("name"))
    if email:
        return ("email", email)
    if linkedin:
        return ("linkedin", linkedin)
    if domain and name:
        return ("domain_name", domain, name)
    synthetic = synthetic_key(lead)
    if synthetic:
        return ("synthetic", synthetic.split(":", 1)[1])
    return None


def identity_value(lead: dict[str, Any]) -> str | None:
    """Return the persisted single-column form of an identity key."""
    parts = identity_parts(lead)
    if not parts:
        return None
    return "|".join(parts)


def lead_dict(row: Any) -> dict[str, Any]:
    """Project a Lead ORM row into the identity input shape."""
    return {
        "source": row.source,
        "name": row.name,
        "title": row.title,
        "company": row.company,
        "domain": row.domain,
        "email": row.email,
        "phone": row.phone,
        "linkedin_url": row.linkedin_url,
        "location": row.location,
    }
