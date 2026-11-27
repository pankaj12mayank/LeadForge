from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Any

from app.config import settings


def send_email(
    to: str,
    subject: str,
    body: str,
    *,
    html: str | None = None,
    smtp: dict[str, Any] | None = None,
) -> None:
    cfg = smtp or {
        "host": settings.SMTP_HOST,
        "port": settings.SMTP_PORT,
        "user": settings.SMTP_USER,
        "password": settings.SMTP_PASSWORD,
        "from": settings.SMTP_FROM,
        "tls": settings.SMTP_TLS,
    }
    if not cfg.get("host"):
        print(f"[DEV EMAIL] to={to} subject={subject}\n{body}", flush=True)
        return

    msg = EmailMessage()
    msg["From"] = cfg.get("from") or settings.SMTP_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")

    with smtplib.SMTP(str(cfg["host"]), int(cfg.get("port") or 587), timeout=10) as s:
        if cfg.get("tls"):
            s.starttls()
        if cfg.get("user"):
            s.login(str(cfg["user"]), str(cfg.get("password") or ""))
        s.send_message(msg)
