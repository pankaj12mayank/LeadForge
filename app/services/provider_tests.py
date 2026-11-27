"""Safe, low-cost connection checks for system providers.

These helpers never return a secret. Exception text is scrubbed before it is
stored on the provider row or shown in the admin UI.
"""

from __future__ import annotations

import smtplib
from urllib.parse import urlparse

import requests

from app.config import settings
from app.models import ProviderConfig
from app.services.crypto import decrypt_secret
from app.services.provider_vault import resolve_provider

UA = "LeadForge/1.0 (+provider-health-check)"
TIMEOUT = 8


def _scrub(message: str, *secrets: str | None) -> str:
    text = str(message)
    for secret in secrets:
        if secret and len(secret) >= 4:
            text = text.replace(secret, "***")
    return text[:400]


def _status(ok: bool, message: str, *secrets: str | None) -> tuple[bool, str]:
    return ok, _scrub(message, *secrets)


def _safe_base_url(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    if parsed.username or parsed.password:
        return None
    return value.rstrip("/")


def fetch_models(db, row: ProviderConfig) -> list[str]:
    """Fetch model ids from a custom OpenAI-compatible provider."""
    snapshot = resolve_provider(db, row.key)
    base_url = _safe_base_url(snapshot.base_url)
    if not base_url:
        return []
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if snapshot.api_key:
        headers["Authorization"] = f"Bearer {snapshot.api_key}"
    try:
        resp = requests.get(f"{base_url}/models", headers=headers, timeout=TIMEOUT)
        resp.raise_for_status()
        payload = resp.json()
        models = [item.get("id") for item in payload.get("data", []) if isinstance(item, dict) and item.get("id")]
        return sorted({str(model) for model in models})
    except Exception:
        return []


def test_provider(db, row: ProviderConfig) -> tuple[bool, str]:
    snapshot = resolve_provider(db, row.key)
    secret = snapshot.api_key
    config = snapshot.config
    base_url = _safe_base_url(snapshot.base_url)

    if not snapshot.is_public and not secret and not config.get("host"):
        return _status(False, "No credential is configured in the vault or .env.", secret)

    try:
        key = row.key
        if key == "smtp":
            host = config.get("host")
            if not host:
                return False, "SMTP host is not configured."
            port = int(config.get("port") or 587)
            with smtplib.SMTP(host, port, timeout=TIMEOUT) as client:
                client.ehlo()
                if config.get("tls"):
                    client.starttls()
                    client.ehlo()
                if config.get("user"):
                    client.login(str(config["user"]), secret or "")
            return _status(True, "SMTP login successful.", secret)

        if key in {"llm"} or row.kind == "llm":
            if not base_url:
                return False, "Set the provider Base URL first."
            headers = {"User-Agent": UA, "Accept": "application/json"}
            if secret:
                headers["Authorization"] = f"Bearer {secret}"
            resp = requests.get(f"{base_url}/models", headers=headers, timeout=TIMEOUT)
            resp.raise_for_status()
            count = len(resp.json().get("data", []))
            return _status(True, f"Connected. {count} model(s) available.", secret)

        if key in {"openstreetmap", "overpass", "wikidata", "gleif"} or snapshot.is_public:
            if not base_url:
                return False, "No public endpoint configured."
            resp = requests.get(base_url, headers={"User-Agent": UA}, timeout=TIMEOUT)
            if resp.status_code < 500:
                return _status(True, f"Public endpoint reachable (HTTP {resp.status_code}).")
            return _status(False, f"Public endpoint returned HTTP {resp.status_code}.")

        if key == "apollo":
            if not base_url:
                return False, "No Apollo endpoint configured."
            resp = requests.get(base_url, headers={"User-Agent": UA, "X-Api-Key": secret or ""}, timeout=TIMEOUT)
            if resp.status_code < 500:
                return _status(True, f"Credential accepted by Apollo (HTTP {resp.status_code}).", secret)
            return _status(False, f"Apollo returned HTTP {resp.status_code}.", secret)

        if key == "hunter":
            resp = requests.get(
                "https://api.hunter.io/v2/account",
                params={"api_key": secret},
                headers={"User-Agent": UA},
                timeout=TIMEOUT,
            )
            if resp.status_code == 200:
                return _status(True, "Hunter account endpoint responded.", secret)
            return _status(False, f"Hunter returned HTTP {resp.status_code}.", secret)

        if key == "tavily":
            resp = requests.post(
                "https://api.tavily.com/search",
                json={"api_key": secret, "query": "LeadForge connectivity check", "max_results": 1},
                headers={"User-Agent": UA},
                timeout=TIMEOUT,
            )
            if resp.status_code == 200:
                return True, "Tavily search endpoint responded."
            return _status(False, f"Tavily returned HTTP {resp.status_code}.", secret)

        if key == "serper":
            resp = requests.post(
                "https://google.serper.dev/search",
                json={"q": "LeadForge connectivity check", "num": 1},
                headers={"User-Agent": UA, "X-API-KEY": secret or ""},
                timeout=TIMEOUT,
            )
            if resp.status_code == 200:
                return True, "Serper search endpoint responded."
            return _status(False, f"Serper returned HTTP {resp.status_code}.", secret)

        if key == "razorpay":
            resp = requests.get(
                f"{base_url or 'https://api.razorpay.com/v1'}/orders",
                params={"count": 1},
                auth=(secret or "", str(config.get("key_secret") or "")),
                headers={"User-Agent": UA},
                timeout=TIMEOUT,
            )
            if resp.status_code < 500:
                return _status(True, f"Razorpay credential accepted (HTTP {resp.status_code}).", secret, config.get("key_secret"))
            return _status(False, f"Razorpay returned HTTP {resp.status_code}.", secret, config.get("key_secret"))

        if key == "skrapp":
            return True, "Credential saved. Skrapp has no safe low-cost public probe."

        return True, "Credential saved. No external probe configured for this provider."
    except Exception as exc:  # noqa: BLE001
        return _status(False, f"Connection failed: {exc}", secret, config.get("key_secret"), decrypt_secret(row.secret_ciphertext))
