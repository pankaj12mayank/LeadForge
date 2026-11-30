"""Tenant outbound webhooks with HMAC signing and replay-safe delivery rows."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models import WebhookDelivery, WebhookEndpoint
from app.services.crypto import decrypt_secret, encrypt_secret
from app.services.provider_tests import validate_external_url

MAX_ATTEMPTS = 3


def sign_payload(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def stable_event_id(event_type: str, identity: Any) -> str:
    digest = hashlib.sha256(str(identity).encode("utf-8")).hexdigest()[:20]
    return f"{event_type}:{digest}"


def create_endpoint(
    db: Session,
    org_id: int,
    name: str,
    url: str,
    events: list[str] | None = None,
    secret: str | None = None,
) -> tuple[WebhookEndpoint, str]:
    valid, reason = validate_external_url(url)
    if not valid:
        raise ValueError(reason)
    plaintext = secret or secrets.token_urlsafe(32)
    endpoint = WebhookEndpoint(
        org_id=org_id,
        name=name.strip() or "Webhook",
        url=url.strip(),
        events=list(events or []),
        secret_ciphertext=encrypt_secret(plaintext),
        enabled=True,
    )
    db.add(endpoint)
    db.flush()
    return endpoint, plaintext


def enqueue_event(
    db: Session,
    org_id: int,
    event_type: str,
    payload: dict[str, Any],
    *,
    event_id: str | None = None,
) -> int:
    """Create one delivery row per subscribed endpoint; duplicates are no-ops."""
    event_id = event_id or stable_event_id(event_type, payload.get("job_id") or payload)
    endpoints = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.org_id == org_id, WebhookEndpoint.enabled.is_(True))
        .all()
    )
    created = 0
    for endpoint in endpoints:
        subscribed = endpoint.events or []
        if subscribed and event_type not in subscribed:
            continue
        exists = db.query(WebhookDelivery).filter(
            WebhookDelivery.org_id == org_id,
            WebhookDelivery.endpoint_id == endpoint.id,
            WebhookDelivery.event_id == event_id,
        ).first()
        if exists:
            continue
        db.add(WebhookDelivery(
            org_id=org_id,
            endpoint_id=endpoint.id,
            event_id=event_id,
            event_type=event_type,
            payload=dict(payload),
            status="pending",
            attempts=0,
        ))
        created += 1
    if created:
        db.flush()
    return created


async def deliver_pending(
    db: Session,
    *,
    client: httpx.AsyncClient | None = None,
    limit: int = 50,
) -> list[WebhookDelivery]:
    """Attempt pending deliveries. Caller owns the DB transaction commit."""
    rows = (
        db.query(WebhookDelivery)
        .filter(
            WebhookDelivery.status != "delivered",
            WebhookDelivery.attempts < MAX_ATTEMPTS,
        )
        .order_by(WebhookDelivery.created_at)
        .limit(max(1, limit))
        .all()
    )
    if not rows:
        return []

    owns_client = client is None
    client = client or httpx.AsyncClient(timeout=settings.WEBHOOK_TIMEOUT)
    touched: list[WebhookDelivery] = []
    try:
        for row in rows:
            endpoint = db.get(WebhookEndpoint, row.endpoint_id)
            secret = decrypt_secret(endpoint.secret_ciphertext) if endpoint else None
            if not endpoint or not endpoint.enabled or not secret:
                row.status = "failed"
                row.last_error = "endpoint unavailable"
                touched.append(row)
                continue
            body = json.dumps(
                {
                    "id": row.event_id,
                    "type": row.event_type,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "data": row.payload or {},
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "X-LeadForge-Event": row.event_type,
                "X-LeadForge-Event-Id": row.event_id,
                "X-LeadForge-Signature": sign_payload(secret, body),
            }
            row.attempts = int(row.attempts or 0) + 1
            try:
                resp = await client.post(endpoint.url, content=body, headers=headers)
                if resp.status_code < 300:
                    row.status = "delivered"
                    row.delivered_at = datetime.now(timezone.utc)
                    row.last_error = None
                else:
                    row.status = "failed"
                    row.last_error = f"HTTP {resp.status_code}"
            except Exception as exc:  # noqa: BLE001
                row.status = "failed"
                row.last_error = str(exc)[:500]
            touched.append(row)
        db.commit()
        return touched
    finally:
        if owns_client:
            await client.aclose()
