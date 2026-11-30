"""Fast local verification checks persisted per lead field."""
from __future__ import annotations

import re
from typing import Any

from app.services import identity

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
_DOMAIN_RE = re.compile(r"^(?:https?://)?(?:www\.)?[a-z0-9.-]+\.[a-z]{2,}$", re.I)
_LINKEDIN_RE = re.compile(r"^https?://(?:www\.)?linkedin\.com/in/[a-z0-9-]+/?$", re.I)


def _result(kind: str, status: str, confidence: float, **extra: Any) -> dict[str, Any]:
    return {
        "kind": kind,
        "status": status,
        "provider": "local-syntax",
        "confidence": confidence,
        "checked_at": None,
        "raw": extra or None,
    }


def verify_lead(lead: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    email = identity.norm(lead.get("email"))
    if email:
        ok = bool(_EMAIL_RE.match(email))
        out.append(_result("email", "valid" if ok else "invalid", 0.9 if ok else 0.1, value=email))
    else:
        out.append(_result("email", "unknown", 0.0, reason="missing"))

    domain = identity.norm_domain(lead.get("domain"))
    if domain:
        ok = bool(_DOMAIN_RE.match(domain))
        out.append(_result("domain", "valid" if ok else "invalid", 0.8 if ok else 0.1, value=domain))
    else:
        out.append(_result("domain", "unknown", 0.0, reason="missing"))

    linkedin = identity.norm_linkedin(lead.get("linkedin_url"))
    if linkedin:
        ok = bool(_LINKEDIN_RE.match(linkedin))
        out.append(_result("linkedin", "valid" if ok else "invalid", 0.8 if ok else 0.2, value=linkedin))
    else:
        out.append(_result("linkedin", "unknown", 0.0, reason="missing"))

    phone = identity.norm(lead.get("phone"))
    if phone:
        digits = re.sub(r"\D", "", phone)
        ok = 7 <= len(digits) <= 15
        out.append(_result("phone", "valid" if ok else "invalid", 0.6 if ok else 0.2, digits=len(digits)))
    else:
        out.append(_result("phone", "unknown", 0.0, reason="missing"))

    return out
