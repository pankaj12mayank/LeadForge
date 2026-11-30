from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import Lead
from app.services import identity


def _key(lead: dict) -> tuple[str, ...] | None:
    """Backward-compatible tuple form of the canonical identity key."""
    return identity.identity_parts(lead)


def _persisted_key(lead: dict) -> str | None:
    key = identity.identity_value(lead)
    if key:
        lead["identity_key"] = key
    return key


def merge_incoming(leads: list[dict]) -> list[dict]:
    """Deduplicate within a single job batch, including keyless records."""
    seen: set[str] = set()
    out: list[dict] = []
    for lead in leads:
        key = _persisted_key(lead)
        if key is None or key in seen:
            continue
        seen.add(key)
        out.append(lead)
    return out


def merge_against_org(leads: list[dict], org_id: int, db: Session) -> list[dict]:
    """Remove leads already owned by the org, using persisted identity keys."""
    seen: set[str] = set()
    for row in db.query(Lead).filter(Lead.org_id == org_id).all():
        if row.identity_key:
            seen.add(row.identity_key)
        derived = identity.identity_value(identity.lead_dict(row))
        if derived:
            seen.add(derived)

    out: list[dict] = []
    for lead in leads:
        key = _persisted_key(lead)
        if key is None or key in seen:
            continue
        seen.add(key)
        out.append(lead)
    return out
