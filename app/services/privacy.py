"""Privacy/DSAR helpers: SLA tracking, data bundles, opt-out and log redaction."""
from __future__ import annotations

import enum
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    Lead,
    Membership,
    Organization,
    Payment,
    PrivacyRequest,
    PrivacyRequestStatus,
    PrivacyRequestType,
    Subscription,
    SuppressionList,
    User,
)
from app.services import suppression

_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}\b", re.I)
_PHONE_RE = re.compile(r"(?<!\w)(?:\+\d{1,3}[\s\-]?)?(?:\d[\s\-]?){9,13}\d(?!\w)")
_SECRET_RE = re.compile(r"\b(?:sk|rk|lfk|whsec)_[A-Za-z0-9_\-]{8,}\b")
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}")

_SKIP_FIELDS = {
    "password_hash", "key_hash", "secret", "secret_ciphertext", "token_hash",
    "webhook_secret", "api_secret",
    # Never expose lead origin/source plumbing in DSAR bundles.
    "source", "raw",
}


def redact_pii(text: Any) -> Any:
    """Redact emails, phone numbers and credential-like strings from log text."""
    if not isinstance(text, str):
        return text
    value = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    value = _SECRET_RE.sub("[REDACTED_SECRET]", value)
    value = _BEARER_RE.sub(r"\1[REDACTED_SECRET]", value)
    return _PHONE_RE.sub("[REDACTED_PHONE]", value)


class PIIRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_pii(record.msg)
        if isinstance(record.args, dict):
            record.args = {k: redact_pii(v) for k, v in record.args.items()}
        elif record.args:
            record.args = tuple(redact_pii(v) for v in record.args)
        return True


def configure_log_redaction() -> None:
    """Attach redaction to root/worker handlers before any worker poll runs."""
    if not settings.PII_LOG_REDACTION:
        return
    redactor = PIIRedactingFilter()
    seen: set[int] = set()
    for logger_name in (None, "leadforge.worker", "leadforge"):
        logger = logging.getLogger(logger_name)
        if id(redactor) in seen:
            continue
        seen.add(id(redactor))
        for handler in logger.handlers:
            if not any(isinstance(f, PIIRedactingFilter) for f in handler.filters):
                handler.addFilter(redactor)


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    return value


def _row_dict(row: Any) -> dict[str, Any]:
    return {
        col: _jsonable(getattr(row, col))
        for col in row.__table__.columns.keys()
        if col not in _SKIP_FIELDS
    }


def email_domain(email: str) -> str | None:
    text = (email or "").strip().lower()
    return text.rsplit("@", 1)[1] if "@" in text else None


def create_privacy_request(
    db: Session,
    *,
    org_id: int,
    requested_by: int,
    kind: str | PrivacyRequestType,
    subject_email: str = "",
    note: str = "",
) -> PrivacyRequest:
    if isinstance(kind, str):
        kind = PrivacyRequestType(kind.strip().lower())
    due = datetime.now(timezone.utc) + timedelta(days=max(1, int(settings.DSAR_SLA_DAYS)))
    row = PrivacyRequest(
        org_id=org_id,
        requested_by=requested_by,
        kind=kind,
        subject_email=(subject_email or "").strip().lower(),
        subject_domain=email_domain(subject_email),
        status=PrivacyRequestStatus.open,
        due_at=due,
        note=note,
    )
    db.add(row)
    db.flush()
    return row


def sla_state(row: PrivacyRequest, *, at: datetime | None = None) -> str:
    if row.status == PrivacyRequestStatus.completed:
        return "completed"
    now = at or datetime.now(timezone.utc)
    remaining = (row.due_at - now).total_seconds() / 86400
    if remaining < 0:
        return "overdue"
    if remaining <= 2:
        return "due_soon"
    return "on_track"


def access_bundle(db: Session, org: Organization, user: User) -> dict[str, Any]:
    """Machine-readable DSAR bundle. Secrets and credential hashes are excluded."""
    return {
        "generated_at": _jsonable(datetime.now(timezone.utc)),
        "data_region": org.data_region,
        "organization": _row_dict(org),
        "account": _row_dict(user),
        "memberships": [
            _row_dict(m)
            for m in db.query(Membership).filter(Membership.org_id == org.id).all()
        ],
        "subscriptions": [
            _row_dict(s)
            for s in db.query(Subscription).filter(Subscription.org_id == org.id).all()
        ],
        "payments": [
            _row_dict(p)
            for p in db.query(Payment).filter(Payment.org_id == org.id).all()
        ],
        "leads": [
            _row_dict(l)
            for l in db.query(Lead).filter(Lead.org_id == org.id).all()
        ],
        "privacy_requests": [
            _row_dict(r)
            for r in db.query(PrivacyRequest).filter(PrivacyRequest.org_id == org.id).all()
        ],
    }


def _ensure_suppression(
    db: Session,
    *,
    org_id: int,
    kind: str,
    value: str,
    reason: str,
    created_by: int,
) -> None:
    normalized = suppression.normalize(kind, value)
    if not normalized:
        return
    exists = db.query(SuppressionList).filter(
        SuppressionList.org_id == org_id,
        SuppressionList.kind == kind,
        SuppressionList.normalized_value == normalized,
    ).first()
    if exists:
        return
    db.add(SuppressionList(
        org_id=org_id,
        kind=kind,
        normalized_value=normalized,
        reason=reason[:255],
        source="dsar",
        created_by=created_by,
    ))


def complete_privacy_request(db: Session, row: PrivacyRequest) -> dict[str, Any]:
    """Apply the requested action and close the DSAR with an audit-friendly summary."""
    if row.status == PrivacyRequestStatus.completed:
        return {"already_completed": True, "deleted_leads": 0}

    deleted = 0
    if row.kind == PrivacyRequestType.delete:
        email = (row.subject_email or "").strip().lower()
        if email:
            leads = db.query(Lead).filter(
                Lead.org_id == row.org_id,
                Lead.email.ilike(email),
            ).all()
            deleted = len(leads)
            for lead in leads:
                db.delete(lead)
            _ensure_suppression(
                db, org_id=row.org_id, kind="email", value=email,
                reason=f"DSAR delete #{row.id}", created_by=row.requested_by,
            )
    elif row.kind == PrivacyRequestType.opt_out:
        org = db.get(Organization, row.org_id)
        if org:
            org.sale_opt_out = True
        _ensure_suppression(
            db, org_id=row.org_id, kind="email", value=row.subject_email,
            reason=f"DSAR opt-out #{row.id}", created_by=row.requested_by,
        )
        domain = email_domain(row.subject_email)
        if domain:
            _ensure_suppression(
                db, org_id=row.org_id, kind="domain", value=domain,
                reason=f"DSAR opt-out #{row.id}", created_by=row.requested_by,
            )

    row.status = PrivacyRequestStatus.completed
    row.completed_at = datetime.now(timezone.utc)
    db.flush()
    return {"already_completed": False, "deleted_leads": deleted}
