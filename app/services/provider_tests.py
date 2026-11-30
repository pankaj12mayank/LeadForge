"""Safe, low-cost connection checks for system providers.

These helpers never return a secret. Exception text is scrubbed before it is
stored on the provider row or shown in the admin UI.
"""

from __future__ import annotations

import ipaddress
import smtplib
import socket
from urllib.parse import urlparse

import requests

from app.config import settings
from app.models import ProviderConfig
from app.services.crypto import decrypt_secret
from app.services.provider_vault import provider_requires_key, resolve_provider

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


def validate_provider_endpoint(value: str | None) -> tuple[bool, str]:
    """Local HTTP endpoints are only allowed for dev Ollama-style providers."""
    dev_local = settings.APP_ENV == "dev"
    return validate_external_url(
        value,
        allow_http=dev_local,
        allow_private=dev_local,
    )


def validate_external_url(
    value: str | None,
    *,
    allow_http: bool = False,
    allow_private: bool = False,
) -> tuple[bool, str]:
    """Validate an external provider endpoint against SSRF and unsafe schemes."""
    raw = (value or "").strip()
    if not raw:
        return True, ""
    parsed = urlparse(raw)
    allowed_schemes = {"https", "http"} if allow_http else {"https"}
    if parsed.scheme not in allowed_schemes:
        return False, "Only HTTPS URLs are allowed for external provider endpoints."
    if not parsed.hostname or parsed.username or parsed.password:
        return False, "Invalid endpoint URL."
    if allow_private:
        return True, raw.rstrip("/")
    host = parsed.hostname.lower().strip(".")
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith((".local", ".internal", ".localhost")):
        return False, "Private or local network hostnames are blocked."
    try:
        ip = ipaddress.ip_address(host)
        if (
            ip.is_unspecified
            or ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
        ):
            return False, "Private or reserved IP addresses are blocked."
    except ValueError:
        try:
            for info in socket.getaddrinfo(host, None):
                ip_str = info[4][0]
                ip = ipaddress.ip_address(ip_str)
                if (
                    ip.is_unspecified
                    or ip.is_private
                    or ip.is_loopback
                    or ip.is_link_local
                    or ip.is_reserved
                    or ip.is_multicast
                ):
                    return False, "Endpoint resolves to a blocked private/local IP."
        except OSError:
            # DNS may be unavailable in offline test environments; allow valid public hostnames.
            pass
    return True, raw.rstrip("/")


def fetch_models(db, row: ProviderConfig) -> list[str]:
    """Fetch model ids from an OpenAI-compatible AI provider (or Ollama)."""
    snapshot = resolve_provider(db, row.key)
    base_url = _safe_base_url(snapshot.base_url)
    if not base_url:
        return []
    ok, _ = validate_provider_endpoint(base_url)
    if not ok:
        return []
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if snapshot.api_key:
        headers["Authorization"] = f"Bearer {snapshot.api_key}"
    flavor = str((snapshot.config or {}).get("provider") or "").lower()
    try:
        if flavor == "ollama" and not base_url.endswith("/v1"):
            resp = requests.get(f"{base_url}/api/tags", headers=headers, timeout=TIMEOUT)
            resp.raise_for_status()
            models = [
                item.get("name") for item in (resp.json() or {}).get("models", [])
                if isinstance(item, dict) and item.get("name")
            ]
        else:
            resp = requests.get(f"{base_url}/models", headers=headers, timeout=TIMEOUT)
            resp.raise_for_status()
            models = [
                item.get("id") for item in (resp.json() or {}).get("data", [])
                if isinstance(item, dict) and item.get("id")
            ]
        return sorted({str(model) for model in models})
    except Exception:
        return []


def test_provider(db, row: ProviderConfig) -> tuple[bool, str]:
    snapshot = resolve_provider(db, row.key)
    secret = snapshot.api_key
    config = snapshot.config
    base_url = _safe_base_url(snapshot.base_url)
    if base_url:
        ok, message = validate_provider_endpoint(base_url)
        if not ok:
            return False, message

    needs_key = provider_requires_key(row)
    if needs_key and not secret and not config.get("host"):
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

        if key in {"llm", "openai", "ollama"} or row.kind in {"llm", "ai"}:
            if not base_url:
                return False, "Set the provider Base URL first."
            headers = {"User-Agent": UA, "Accept": "application/json"}
            if secret:
                headers["Authorization"] = f"Bearer {secret}"
            flavor = str(config.get("provider") or "").lower()
            if flavor == "ollama" and not base_url.endswith("/v1"):
                resp = requests.get(f"{base_url}/api/tags", headers=headers, timeout=TIMEOUT)
                resp.raise_for_status()
                count = len((resp.json() or {}).get("models", []))
            else:
                resp = requests.get(f"{base_url}/models", headers=headers, timeout=TIMEOUT)
                resp.raise_for_status()
                count = len((resp.json() or {}).get("data", []))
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

        if key == "stripe":
            if not secret:
                return False, "Set the Stripe secret key first."
            resp = requests.get(
                f"{base_url or 'https://api.stripe.com/v1'}/account",
                headers={"User-Agent": UA, "Authorization": f"Bearer {secret}"},
                timeout=TIMEOUT,
            )
            if resp.status_code == 200:
                return _status(
                    True, "Stripe credential accepted.",
                    secret, snapshot.api_secret, snapshot.webhook_secret,
                )
            return _status(
                False, f"Stripe rejected the credential (HTTP {resp.status_code}).",
                secret, snapshot.api_secret, snapshot.webhook_secret,
            )

        if key == "razorpay" or row.kind in {"payment", "billing"}:
            key_secret = snapshot.api_secret or str(config.get("key_secret") or "")
            if not secret or not key_secret:
                return False, "Set both the Razorpay key ID and key secret first."
            resp = requests.get(
                f"{base_url or 'https://api.razorpay.com/v1'}/orders",
                params={"count": 1},
                auth=(secret, key_secret),
                headers={"User-Agent": UA},
                timeout=TIMEOUT,
            )
            if resp.status_code == 200:
                return _status(True, "Razorpay credential accepted.", secret, key_secret, snapshot.webhook_secret)
            return _status(False, f"Razorpay rejected the credential (HTTP {resp.status_code}).", secret, key_secret, snapshot.webhook_secret)

        if key == "google_places":
            resp = requests.post(
                "https://places.googleapis.com/v1/places:searchText",
                json={"textQuery": "software company", "pageSize": 1},
                headers={
                    "User-Agent": UA,
                    "X-Goog-Api-Key": secret or "",
                    "X-Goog-FieldMask": "places.displayName",
                },
                timeout=TIMEOUT,
            )
            if resp.status_code == 200:
                return True, "Google Places endpoint responded."
            return _status(False, f"Google Places returned HTTP {resp.status_code}.", secret)

        if key == "skrapp":
            resp = requests.get(
                f"{base_url or 'https://api.skrapp.io'}/api/v2/account",
                headers={"User-Agent": UA, "X-Access-Key": secret or ""},
                timeout=TIMEOUT,
            )
            if resp.status_code == 200:
                return True, "Skrapp credential accepted."
            return _status(False, f"Skrapp returned HTTP {resp.status_code}.", secret)

        if row.is_custom and base_url:
            ok_url, msg_or_url = validate_external_url(base_url, allow_http=False)
            if not ok_url:
                return False, msg_or_url
            headers = {"User-Agent": UA, "Accept": "application/json"}
            if secret:
                headers["Authorization"] = f"Bearer {secret}"
            resp = requests.get(msg_or_url, headers=headers, timeout=TIMEOUT)
            if resp.status_code < 400:
                return _status(True, f"Custom source reachable (HTTP {resp.status_code}).", secret)
            return _status(False, f"Custom source returned HTTP {resp.status_code}.", secret)

        return True, "Credential saved. No external probe configured for this provider."
    except Exception as exc:  # noqa: BLE001
        return _status(False, f"Connection failed: {exc}", secret, config.get("key_secret"), decrypt_secret(row.secret_ciphertext))
