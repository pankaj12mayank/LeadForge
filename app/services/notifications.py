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
    "welcome_signup": {
        "label": "Welcome signup",
        "description": "Sent immediately when a new workspace owner signs up.",
    },
    "password_reset": {
        "label": "Password reset",
        "description": "Sent when a user requests a password reset link.",
    },
    "team_invite": {
        "label": "Team member invited",
        "description": "Sent when a workspace owner adds a new team member.",
    },
    "job_done": {
        "label": "Search completed",
        "description": "Sent when a lead sourcing job finishes.",
    },
    "job_failed": {
        "label": "Search failed",
        "description": "Sent when a sourcing job exhausts its retries.",
    },
    "subscription_activated": {
        "label": "Subscription activated",
        "description": "Sent when a workspace activates or switches to a plan.",
    },
    "payment_receipt": {
        "label": "Payment receipt",
        "description": "Sent after a successful plan payment.",
    },
    "payment_failed": {
        "label": "Payment failed",
        "description": "Sent when a subscription payment attempt fails.",
    },
    "trial_ending": {
        "label": "Trial ending soon",
        "description": "Sent three days before the free trial ends.",
    },
    "trial_expired": {
        "label": "Trial or plan expired",
        "description": "Sent when access expires and the workspace becomes read-only.",
    },
    "dunning_1": {
        "label": "Payment retry — first notice",
        "description": "Sent when a recurring payment first fails and the grace period starts.",
    },
    "dunning_2": {
        "label": "Payment retry — second notice",
        "description": "Sent during the payment grace period.",
    },
    "dunning_3": {
        "label": "Payment retry — final notice",
        "description": "Sent before recurring access is revoked.",
    },
    "subscription_canceled": {
        "label": "Subscription canceled",
        "description": "Sent when a subscription is canceled or revoked.",
    },
    "subscription_paused": {
        "label": "Subscription paused",
        "description": "Sent when a subscription is paused.",
    },
    "payment_action_required": {
        "label": "Payment action required",
        "description": "Sent when a recurring payment needs customer authentication.",
    },
}


def _html(accent: str, bg: str, fg: str, title: str, body: str, badge: str = "LEADFORGE") -> str:
    return f"""<!doctype html>
<html><body style="margin:0;padding:28px 16px;background:{bg};font-family:Segoe UI,Arial,sans-serif;color:{fg};">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:620px;margin:0 auto;background:{bg};border:1px solid {{{{ theme_border }}}};border-radius:14px;overflow:hidden;">
    <tr><td style="padding:22px 28px;border-bottom:3px solid {accent};">
      <div style="font-size:11px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:{accent};margin-bottom:6px;">{badge}</div>
      <div style="font-size:22px;font-weight:800;line-height:1.25;">{title}</div>
    </td></tr>
    <tr><td style="padding:24px 28px;font-size:15px;line-height:1.65;">{body}</td></tr>
    <tr><td style="padding:16px 28px;font-size:12px;color:{{{{ theme_muted }}}};border-top:1px solid {{{{ theme_border }}}};">
      Powered by <strong style="color:{accent};">SSP</strong> &bull; Need help? Reply to {{{{ support_email }}}}
    </td></tr>
  </table>
</body></html>"""


def _cta(url: str, label: str, accent: str = "#C8431A") -> str:
    return (
        f'<p style="margin:24px 0;">'
        f'<a href="{url}" style="display:inline-block;padding:12px 22px;border-radius:10px;'
        f'background:{accent};color:#ffffff;font-weight:700;text-decoration:none;">{label}</a>'
        f"</p>"
    )


DEFAULT_TEMPLATES: dict[str, dict[str, str]] = {
    "welcome_signup": {
        "name": "Welcome signup",
        "subject": "Welcome to {{ app_name }} — your workspace is ready",
        "text_body": (
            "Hi {{ name }},\n\n"
            "Welcome to {{ app_name }}! Your workspace \"{{ workspace_name }}\" is active with {{ credits }} starter credits.\n\n"
            "Start sourcing leads: {{ app_url }}/dashboard\n\n"
            "Powered by SSP"
        ),
        "html_body": _html(
            "#C8431A",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Welcome to {{ app_name }}",
            '<p>Hi <strong>{{ name }}</strong>,</p>'
            '<p>Your workspace <strong>{{ workspace_name }}</strong> is ready with <strong>{{ credits }}</strong> starter credits so you can test natural-language lead discovery right away.</p>'
            + _cta("{{ app_url }}/dashboard", "Open workspace")
            + '<p style="font-size:13px;color:{{ theme_muted }};">Tip: describe your ideal customer in plain English and let the sourcing waterfall verify contact emails automatically.</p>',
            badge="WORKSPACE READY",
        ),
        "theme": "light",
    },
    "password_reset": {
        "name": "Password reset",
        "subject": "Reset your {{ app_name }} password",
        "text_body": "Reset your {{ app_name }} password:\n{{ reset_url }}\n\nThis link expires in {{ expires_minutes }} minutes.\n\nPowered by SSP",
        "html_body": _html(
            "#C8431A",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Reset your password",
            '<p>We received a request to reset your {{ app_name }} password.</p>'
            + _cta("{{ reset_url }}", "Reset password")
            + '<p style="font-size:13px;color:{{ theme_muted }};">This link expires in {{ expires_minutes }} minutes. If you did not request it, you can safely ignore this email.</p>',
            badge="ACCOUNT SECURITY",
        ),
        "theme": "light",
    },
    "team_invite": {
        "name": "Team member invited",
        "subject": "You're added to {{ workspace_name }} on {{ app_name }}",
        "text_body": (
            "{{ owner_name }} added {{ member_email }} to the \"{{ workspace_name }}\" workspace on {{ app_name }}.\n\n"
            "Sign in at {{ app_url }}/login to collaborate on searches and lead lists.\n\n"
            "Powered by SSP"
        ),
        "html_body": _html(
            "#C8431A",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "You're invited to {{ workspace_name }}",
            '<p><strong>{{ owner_name }}</strong> added <strong>{{ member_email }}</strong> as a member of <strong>{{ workspace_name }}</strong> on {{ app_name }}.</p>'
            '<p>You now have workspace access to run lead searches, review scored prospects, and collaborate with your team.</p>'
            + _cta("{{ app_url }}/login", "Sign in to workspace"),
            badge="TEAM ACCESS",
        ),
        "theme": "light",
    },
    "job_done": {
        "name": "Search completed",
        "subject": "Your {{ app_name }} lead list is ready",
        "text_body": "Your search for \"{{ query }}\" finished with {{ lead_count }} leads.\n\nOpen {{ app_url }} to review and export them.\n\nPowered by SSP",
        "html_body": _html(
            "#C8431A",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Your lead list is ready",
            '<p>Your search for <strong>{{ query }}</strong> finished with <strong>{{ lead_count }}</strong> leads ready for review.</p>'
            + _cta("{{ app_url }}/dashboard", "Review & export leads"),
            badge="SEARCH COMPLETE",
        ),
        "theme": "light",
    },
    "job_failed": {
        "name": "Search failed",
        "subject": "Your {{ app_name }} search could not finish",
        "text_body": "We could not complete your search for \"{{ query }}\".\n\nReason: {{ error }}\n\nNo credits were charged for undelivered leads.\n\nPowered by SSP",
        "html_body": _html(
            "#B42318",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Search could not finish",
            '<p>We could not complete your search for <strong>{{ query }}</strong>.</p>'
            '<p style="padding:10px 12px;border:1px solid {{ theme_border }};border-radius:8px;font-size:13px;"><strong>Reason:</strong> {{ error }}</p>'
            '<p>No credits were charged for undelivered leads — your reserved quota has been refunded automatically.</p>'
            + _cta("{{ app_url }}/dashboard", "Retry search", "#B42318"),
            badge="SEARCH ALERT",
        ),
        "theme": "light",
    },
    "subscription_activated": {
        "name": "Subscription activated",
        "subject": "Your {{ plan_name }} plan is active — {{ app_name }}",
        "text_body": (
            "Your workspace \"{{ workspace_name }}\" is now on the {{ plan_name }} plan ({{ credits }} credits/period).\n\n"
            "Manage billing at {{ app_url }}/billing\n\n"
            "Powered by SSP"
        ),
        "html_body": _html(
            "#157347",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "{{ plan_name }} plan activated",
            '<p>Your workspace <strong>{{ workspace_name }}</strong> is now active on the <strong>{{ plan_name }}</strong> plan with <strong>{{ credits }}</strong> credits included.</p>'
            + _cta("{{ app_url }}/billing", "View subscription", "#157347"),
            badge="PLAN ACTIVE",
        ),
        "theme": "light",
    },
    "payment_receipt": {
        "name": "Payment receipt",
        "subject": "Payment received — {{ app_name }}",
        "text_body": (
            "We received your payment of {{ amount }} for the {{ plan_name }} plan ({{ credits }} credits) via {{ gateway }}.\n"
            "Reference: #{{ payment_id }}\n\n"
            "Thank you.\n\nPowered by SSP"
        ),
        "html_body": _html(
            "#157347",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Payment received",
            '<p>We received your payment of <strong>{{ amount }}</strong> for the <strong>{{ plan_name }}</strong> plan (<strong>{{ credits }}</strong> credits added).</p>'
            '<p style="font-size:13px;color:{{ theme_muted }};">Gateway: <strong>{{ gateway }}</strong> &bull; Reference: <strong>#{{ payment_id }}</strong></p>'
            + _cta("{{ app_url }}/billing", "View billing history", "#157347"),
            badge="PAYMENT RECEIPT",
        ),
        "theme": "light",
    },
    "payment_failed": {
        "name": "Payment failed",
        "subject": "Payment could not be completed — {{ app_name }}",
        "text_body": (
            "Your payment of {{ amount }} for the {{ plan_name }} plan via {{ gateway }} could not be completed.\n"
            "Reason: {{ reason }}\n\n"
            "Please retry from {{ app_url }}/billing.\n\nPowered by SSP"
        ),
        "html_body": _html(
            "#B42318",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Payment could not be completed",
            '<p>Your payment of <strong>{{ amount }}</strong> for the <strong>{{ plan_name }}</strong> plan via <strong>{{ gateway }}</strong> did not go through.</p>'
            '<p style="padding:10px 12px;border:1px solid {{ theme_border }};border-radius:8px;font-size:13px;"><strong>Reason:</strong> {{ reason }}</p>'
            + _cta("{{ app_url }}/billing", "Retry payment", "#B42318"),
            badge="BILLING ALERT",
        ),
        "theme": "light",
    },
    "trial_ending": {
        "name": "Trial ending soon",
        "subject": "Your {{ app_name }} trial ends in 3 days",
        "text_body": (
            "Hi,\n\nYour free trial for {{ workspace_name }} ends in 3 days.\n"
            "Choose a plan to keep sourcing leads without interruption: {{ billing_url }}\n\nPowered by SSP"
        ),
        "html_body": _html(
            "#B54708",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Your free trial ends soon",
            '<p>Your free trial for <strong>{{ workspace_name }}</strong> ends in 3 days.</p>'
            + _cta("{{ billing_url }}", "Choose a plan", "#B54708"),
            badge="TRIAL UPDATE",
        ),
        "theme": "light",
    },
    "trial_expired": {
        "name": "Trial or plan expired",
        "subject": "Your {{ app_name }} access has ended",
        "text_body": (
            "Hi,\n\nYour trial or subscription for {{ workspace_name }} has ended, so new searches are paused.\n"
            "Your existing leads are still available. Choose a plan to continue: {{ billing_url }}\n\nPowered by SSP"
        ),
        "html_body": _html(
            "#B42318",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Your access has ended",
            '<p>Your trial or subscription for <strong>{{ workspace_name }}</strong> has ended. New searches are paused, but your saved leads remain.</p>'
            + _cta("{{ billing_url }}", "Choose a plan", "#B42318"),
            badge="ACCESS UPDATE",
        ),
        "theme": "light",
    },
    "dunning_1": {
        "name": "Payment failed — first notice",
        "subject": "Action needed: your {{ app_name }} payment failed",
        "text_body": (
            "Hi,\n\nWe could not renew {{ plan_name }} for {{ workspace_name }}.\n"
            "You have {{ grace_days }} days to update your payment method before access is paused.\n"
            "Update billing: {{ billing_url }}\n\nPowered by SSP"
        ),
        "html_body": _html(
            "#B54708",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "We could not renew your plan",
            '<p>We could not renew <strong>{{ plan_name }}</strong> for <strong>{{ workspace_name }}</strong>.</p>'
            '<p>You have <strong>{{ grace_days }} days</strong> to update your payment method.</p>'
            + _cta("{{ billing_url }}", "Update payment method", "#B54708"),
            badge="PAYMENT ACTION",
        ),
        "theme": "light",
    },
    "dunning_2": {
        "name": "Payment failed — reminder",
        "subject": "Reminder: update your {{ app_name }} payment method",
        "text_body": (
            "Hi,\n\nYour {{ plan_name }} payment for {{ workspace_name }} is still failing.\n"
            "Please update billing within {{ grace_days }} days: {{ billing_url }}\n\nPowered by SSP"
        ),
        "html_body": _html(
            "#B54708",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Payment still needs attention",
            '<p>Your <strong>{{ plan_name }}</strong> payment for <strong>{{ workspace_name }}</strong> is still failing.</p>'
            + _cta("{{ billing_url }}", "Update payment method", "#B54708"),
            badge="PAYMENT REMINDER",
        ),
        "theme": "light",
    },
    "dunning_3": {
        "name": "Payment failed — final notice",
        "subject": "Final notice: {{ app_name }} access will pause soon",
        "text_body": (
            "Hi,\n\nThis is the final reminder for the failed {{ plan_name }} payment on {{ workspace_name }}.\n"
            "Update billing now to avoid interruption: {{ billing_url }}\n\nPowered by SSP"
        ),
        "html_body": _html(
            "#B42318",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Final payment reminder",
            '<p>This is the final reminder for the failed <strong>{{ plan_name }}</strong> payment.</p>'
            + _cta("{{ billing_url }}", "Update payment method", "#B42318"),
            badge="FINAL NOTICE",
        ),
        "theme": "light",
    },
    "subscription_canceled": {
        "name": "Subscription canceled",
        "subject": "Your {{ app_name }} subscription was canceled",
        "text_body": (
            "Hi,\n\nThe {{ plan_name }} subscription for {{ workspace_name }} has been canceled.\n"
            "You can restart any time at {{ billing_url }}.\n\nPowered by SSP"
        ),
        "html_body": _html(
            "#57606A",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Subscription canceled",
            '<p>The <strong>{{ plan_name }}</strong> subscription for <strong>{{ workspace_name }}</strong> has been canceled.</p>'
            + _cta("{{ billing_url }}", "View billing", "#57606A"),
            badge="PLAN UPDATE",
        ),
        "theme": "light",
    },
    "subscription_paused": {
        "name": "Subscription paused",
        "subject": "Your {{ app_name }} subscription is paused",
        "text_body": (
            "Hi,\n\nThe {{ plan_name }} subscription for {{ workspace_name }} is paused.\n"
            "Resume it at {{ billing_url }}.\n\nPowered by SSP"
        ),
        "html_body": _html(
            "#B54708",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Subscription paused",
            '<p>The <strong>{{ plan_name }}</strong> subscription for <strong>{{ workspace_name }}</strong> is paused.</p>'
            + _cta("{{ billing_url }}", "Manage subscription", "#B54708"),
            badge="PLAN UPDATE",
        ),
        "theme": "light",
    },
    "payment_action_required": {
        "name": "Payment action required",
        "subject": "Please confirm your {{ app_name }} payment",
        "text_body": (
            "Hi,\n\nYour payment for {{ workspace_name }} needs an extra confirmation step.\n"
            "Review it here: {{ invoice_url }}\n\nPowered by SSP"
        ),
        "html_body": _html(
            "#B54708",
            "{{ theme_bg }}",
            "{{ theme_fg }}",
            "Payment needs confirmation",
            '<p>Your payment for <strong>{{ workspace_name }}</strong> needs an extra confirmation step.</p>'
            + _cta("{{ invoice_url or billing_url }}", "Confirm payment", "#B54708"),
            badge="PAYMENT ACTION",
        ),
        "theme": "light",
    },
}


_LEGACY_THEME_COLORS = {
    "#0D1117": "{{ theme_bg }}",
    "#EEF1F5": "{{ theme_fg }}",
    "#8B949E": "{{ theme_muted }}",
    "#30363D": "{{ theme_border }}",
    "#7C5CFC": "#C8431A",
}

_TEMPLATE_VARIABLE_DOCS: dict[str, dict[str, str]] = {
    "welcome_signup": {"name": "Owner name", "workspace_name": "Workspace name", "credits": "Starter credits"},
    "password_reset": {"reset_url": "Reset link URL", "expires_minutes": "Expiry minutes"},
    "team_invite": {"owner_name": "Inviting owner", "workspace_name": "Workspace name", "member_email": "Member email"},
    "job_done": {"query": "Search query", "lead_count": "Leads delivered", "app_url": "Workspace URL"},
    "job_failed": {"query": "Search query", "error": "Failure reason"},
    "subscription_activated": {"workspace_name": "Workspace name", "plan_name": "Plan name", "credits": "Plan credits"},
    "payment_receipt": {"amount": "Formatted amount", "plan_name": "Plan name", "credits": "Credits added", "gateway": "Payment gateway", "payment_id": "Payment ID"},
    "payment_failed": {"amount": "Formatted amount", "plan_name": "Plan name", "gateway": "Payment gateway", "reason": "Failure reason"},
    "trial_ending": {"workspace_name": "Workspace name", "billing_url": "Billing page URL"},
    "trial_expired": {"workspace_name": "Workspace name", "billing_url": "Billing page URL"},
    "dunning_1": {"workspace_name": "Workspace name", "plan_name": "Plan name", "grace_days": "Grace days", "billing_url": "Billing page URL"},
    "dunning_2": {"workspace_name": "Workspace name", "plan_name": "Plan name", "grace_days": "Grace days", "billing_url": "Billing page URL"},
    "dunning_3": {"workspace_name": "Workspace name", "plan_name": "Plan name", "grace_days": "Grace days", "billing_url": "Billing page URL"},
    "subscription_canceled": {"workspace_name": "Workspace name", "plan_name": "Plan name", "billing_url": "Billing page URL"},
    "subscription_paused": {"workspace_name": "Workspace name", "plan_name": "Plan name", "billing_url": "Billing page URL"},
    "payment_action_required": {"workspace_name": "Workspace name", "invoice_url": "Hosted invoice URL", "billing_url": "Billing page URL"},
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
        var_docs = _TEMPLATE_VARIABLE_DOCS.get(key, {})
        if not row:
            db.add(EmailTemplate(key=key, is_active=True, variables_json=var_docs, **data))
        else:
            _normalize_theme_tokens(row)
            if not row.variables_json and var_docs:
                row.variables_json = var_docs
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
        "welcome_signup": {"name": "Alex", "workspace_name": "Acme Corp", "credits": 25},
        "password_reset": {"reset_url": "#", "expires_minutes": 60},
        "team_invite": {"owner_name": "Alex", "workspace_name": "Acme Corp", "member_email": "teammate@acme.com"},
        "job_done": {"query": "your search", "lead_count": 0, "app_url": settings.BASE_URL},
        "job_failed": {"query": "your search", "error": "Unknown error"},
        "subscription_activated": {"workspace_name": "Acme Corp", "plan_name": "Growth", "credits": 250},
        "payment_receipt": {"amount": "₹1,499", "plan_name": "Growth", "credits": 250, "gateway": "Razorpay", "payment_id": "1042"},
        "payment_failed": {"amount": "$99", "plan_name": "Growth", "gateway": "Stripe", "reason": "Card declined"},
        "trial_ending": {"workspace_name": "Acme Corp", "billing_url": f"{settings.BASE_URL}/billing/portal"},
        "trial_expired": {"workspace_name": "Acme Corp", "billing_url": f"{settings.BASE_URL}/billing/portal"},
        "dunning_1": {"workspace_name": "Acme Corp", "plan_name": "Growth", "grace_days": 7, "billing_url": f"{settings.BASE_URL}/billing/portal"},
        "dunning_2": {"workspace_name": "Acme Corp", "plan_name": "Growth", "grace_days": 7, "billing_url": f"{settings.BASE_URL}/billing/portal"},
        "dunning_3": {"workspace_name": "Acme Corp", "plan_name": "Growth", "grace_days": 7, "billing_url": f"{settings.BASE_URL}/billing/portal"},
        "subscription_canceled": {"workspace_name": "Acme Corp", "plan_name": "Growth", "billing_url": f"{settings.BASE_URL}/billing/portal"},
        "subscription_paused": {"workspace_name": "Acme Corp", "plan_name": "Growth", "billing_url": f"{settings.BASE_URL}/billing/portal"},
        "payment_action_required": {"workspace_name": "Acme Corp", "invoice_url": "#", "billing_url": f"{settings.BASE_URL}/billing/portal"},
    }
    return {**defaults.get(key, {}), **context}


def smtp_config(db: Session | None) -> dict[str, Any]:
    snap = resolve_provider(db, "smtp")
    cfg = dict(snap.config or {})
    pw = snap.api_key or ""
    has_pw = bool(pw)
    if db is not None and not has_pw:
        from app.models import ProviderConfig

        row = db.query(ProviderConfig).filter(ProviderConfig.key == "smtp").first()
        if row and row.secret_ciphertext:
            has_pw = True
            cfg = dict(row.config_json or cfg)
    return {
        "host": cfg.get("host") or "",
        "port": int(cfg.get("port") or 587),
        "user": cfg.get("user") or "",
        "password": pw,
        "has_password": has_pw,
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
        ensure_notification_defaults(session)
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
