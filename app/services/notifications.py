"""Notification settings, editable email templates and delivery.

All outbound email goes through `send_notification`. Admins control event
switches and template copy in `/admin/notifications`; SMTP credentials come
from the provider vault with a `.env` fallback.
"""

from __future__ import annotations

from typing import Any

from jinja2 import Environment, select_autoescape
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.models import EmailTemplate, NotificationSetting
from app.services.provider_vault import resolve_provider

_jinja = Environment(autoescape=select_autoescape(["html", "xml"]))

THEME_PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#F6F8FA",
        "fg": "#0D1117",
        "muted": "#57606A",
        "border": "#D0D7DE",
    },
    "dark": {
        "bg": "#0D1117",
        "fg": "#EEF1F5",
        "muted": "#8B949E",
        "border": "#30363D",
    },
}

DEFAULT_EVENTS: dict[str, dict[str, Any]] = {
    "password_reset": {"label": "Password reset", "description": "Sent when a user requests a password reset link."},
    "job_done": {"label": "Search completed", "description": "Sent when a lead sourcing job finishes."},
    "job_failed": {"label": "Search failed", "description": "Sent when a sourcing job exhausts its retries."},
    "payment_receipt": {"label": "Payment receipt", "description": "Sent after a successful subscription charge."},
}


def _html(accent: str, bg: str, fg: str, title: str, body: str) -> str:
    return f"""<!doctype html>
<html><body style="margin:0;padding:24px;background:{bg};font-family:Segoe UI,Arial,sans-serif;color:{fg};">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:620px;margin:0 auto;background:{bg};">
    <tr><td style="padding:24px 28px;border-bottom:4px solid {accent};">
      <div style="font-size:22px;font-weight:800;">{title}</div>
    </td></tr>
    <tr><td style="padding:24px 28px;font-size:15px;line-height:1.65;">{body}</td></tr>
    <tr><td style="padding:18px 28px;font-size:12px;color:{{ theme_muted }};border-top:1px solid {{ theme_border }};">
      Powered by <strong style="color:{accent};">SSP</strong>
    </td></tr>
  </table>
</body></html>"""


DEFAULT_TEMPLATES: dict[str, dict[str, str]] = {
    "password_reset": {
        "name": "Password reset",
        "subject": "Reset your {{ app_name }} password",
        "text_body": "Reset your {{ app_name }} password:\n{{ reset_url }}\n\nThis link expires in {{ expires_minutes }} minutes.\n\nPowered by SSP",
        "html_body": _html(
            "#7C5CFC", "{{ theme_bg }}", "{{ theme_fg }}", "Reset your password",
            '<p>We received a request to reset your {{ app_name }} password.</p>'
            '<p style="margin:24px 0;"><a href="{{ reset_url }}" style="display:inline-block;padding:12px 20px;border-radius:10px;background:#7C5CFC;color:#fff;font-weight:700;text-decoration:none;">Reset password</a></p>'
            '<p>This link expires in {{ expires_minutes }} minutes. If you did not request it, you can ignore this email.</p>',
        ),
        "theme": "light",
    },
    "job_done": {
        "name": "Search completed",
        "subject": "Your {{ app_name }} lead list is ready",
        "text_body": "Your search for \"{{ query }}\" finished with {{ lead_count }} leads.\n\nOpen {{ app_url }} to review and export them.\n\nPowered by SSP",
        "html_body": _html(
            "#7C5CFC", "{{ theme_bg }}", "{{ theme_fg }}", "Your lead list is ready",
            '<p>Your search for <strong>{{ query }}</strong> finished with <strong>{{ lead_count }}</strong> leads.</p>'
            '<p><a href="{{ app_url }}" style="color:#7C5CFC;font-weight:700;">Open LeadForge</a> to review and export them.</p>',
        ),
        "theme": "light",
    },
    "job_failed": {
        "name": "Search failed",
        "subject": "Your {{ app_name }} search could not finish",
        "text_body": "We could not complete your search for \"{{ query }}\".\n\nReason: {{ error }}\n\nNo credits were charged for undelivered leads.\n\nPowered by SSP",
        "html_body": _html(
            "#EF4444", "{{ theme_bg }}", "{{ theme_fg }}", "Search could not finish",
            '<p>We could not complete your search for <strong>{{ query }}</strong>.</p>'
            '<p>Reason: {{ error }}</p><p>No credits were charged for undelivered leads.</p>',
        ),
        "theme": "light",
    },
    "payment_receipt": {
        "name": "Payment receipt",
        "subject": "Payment received — {{ app_name }}",
        "text_body": "We received your payment of {{ amount }} for the {{ plan_name }} plan.\n\nThank you.\n\nPowered by SSP",
        "html_body": _html(
            "#10B981", "{{ theme_bg }}", "{{ theme_fg }}", "Payment received",
            '<p>We received your payment of <strong>{{ amount }}</strong> for the <strong>{{ plan_name }}</strong> plan.</p><p>Thank you for choosing {{ app_name }}.</p>',
        ),
        "theme": "light",
    },
}


_LEGACY_THEME_COLORS = {
    "#0D1117": "{{ theme_bg }}",
    "#EEF1F5": "{{ theme_fg }}",
    "#8B949E": "{{ theme_muted }}",
    "#30363D": "{{ theme_border }}",
}


def _normalize_theme_tokens(template: EmailTemplate) -> None:
    """Upgrade older saved HTML to editable theme tokens, in place."""
    if not template.html_body:
        return
    updated = template.html_body
    for old, token in _LEGACY_THEME_COLORS.items():
        updated = updated.replace(old, token)
    if updated != template.html_body:
        template.html_body = updated


def ensure_notification_defaults(db: Session) -> None:
    for key, data in DEFAULT_EVENTS.items():
        if not db.get(NotificationSetting, key):
            db.add(NotificationSetting(key=key, enabled=True, value=dict(data)))
    for key, data in DEFAULT_TEMPLATES.items():
        row = db.query(EmailTemplate).filter(EmailTemplate.key == key).first()
        if not row:
            db.add(EmailTemplate(key=key, is_active=True, variables_json={}, **data))
        else:
            _normalize_theme_tokens(row)
    db.flush()


def get_events(db: Session) -> dict[str, dict[str, Any]]:
    ensure_notification_defaults(db)
    out: dict[str, dict[str, Any]] = {}
    for key, default in DEFAULT_EVENTS.items():
        row = db.get(NotificationSetting, key)
        out[key] = {
            **default,
            "enabled": bool(row.enabled) if row else True,
            "key": key,
        }
    db.commit()
    return out


def get_templates(db: Session) -> list[EmailTemplate]:
    ensure_notification_defaults(db)
    db.commit()
    return db.query(EmailTemplate).order_by(EmailTemplate.id).all()


def render_template(template: EmailTemplate, context: dict[str, Any]) -> tuple[str, str, str]:
    palette = THEME_PALETTES.get(getattr(template, "theme", "light"), THEME_PALETTES["light"])
    variables = {
        "app_name": settings.APP_NAME,
        "app_url": settings.BASE_URL,
        "support_email": "hello@leadforge.local",
        **{f"theme_{key}": value for key, value in palette.items()},
        **variables_for(template.key, context),
    }
    subject = _jinja.from_string(template.subject).render(**variables)
    text_body = _jinja.from_string(template.text_body).render(**variables)
    html_body = _jinja.from_string(template.html_body).render(**variables) if template.html_body else ""
    return subject, text_body, html_body


def variables_for(key: str, context: dict[str, Any]) -> dict[str, Any]:
    defaults: dict[str, dict[str, Any]] = {
        "password_reset": {"reset_url": "#", "expires_minutes": 60},
        "job_done": {"query": "your search", "lead_count": 0, "app_url": settings.BASE_URL},
        "job_failed": {"query": "your search", "error": "Unknown error"},
        "payment_receipt": {"amount": "₹0", "plan_name": "Starter"},
    }
    return {**defaults.get(key, {}), **context}


def smtp_config(db: Session | None) -> dict[str, Any]:
    snap = resolve_provider(db, "smtp")
    cfg = dict(snap.config or {})
    return {
        "host": cfg.get("host") or "",
        "port": int(cfg.get("port") or 587),
        "user": cfg.get("user") or "",
        "password": snap.api_key or "",
        "from": cfg.get("from") or settings.SMTP_FROM,
        "tls": bool(cfg.get("tls", True)),
    }


def send_notification(
    event_key: str,
    to: str,
    context: dict[str, Any] | None = None,
    db: Session | None = None,
) -> None:
    own_db = db is None
    session = db or SessionLocal()
    try:
        setting = session.get(NotificationSetting, event_key)
        if setting and not setting.enabled:
            return
        template = session.query(EmailTemplate).filter(
            EmailTemplate.key == event_key,
            EmailTemplate.is_active == True,  # noqa: E712
        ).first()
        if not template:
            return
        subject, text_body, html_body = render_template(template, context or {})
        cfg = smtp_config(session)
    finally:
        if own_db:
            session.close()

    from app.services.email import send_email

    send_email(to, subject, text_body, html=html_body, smtp=cfg)
