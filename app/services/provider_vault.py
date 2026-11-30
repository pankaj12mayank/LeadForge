"""System provider vault.

Providers are stored in one `provider_configs` table but are grouped into four
clearly separated concerns:

* lead/source and enrichment providers (including free public directories),
* AI providers (OpenAI-compatible custom endpoints and legacy options),
* payment providers (Razorpay and Stripe),
* email providers (SMTP).

Secrets are encrypted and are only decrypted inside this module or the
connection tester. Everywhere else uses a `ProviderSnapshot`, which can safely
carry resolved credentials for a single job or request.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.models import ProviderConfig
from app.services.crypto import decrypt_secret, mask_secret


@dataclass(frozen=True)
class ProviderSnapshot:
    key: str
    name: str
    kind: str
    enabled: bool = True
    is_public: bool = False
    is_default: bool = False
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    api_secret: str | None = None
    webhook_secret: str | None = None
    config: dict[str, Any] = field(default_factory=dict)

    @property
    def configured(self) -> bool:
        # Local/custom AI endpoints often need no API key but do need a base
        # URL (and usually a model). Public directories are key-less by design.
        ai_endpoint = self.kind in {"llm", "ai"} and bool(self.base_url or self.model or self.config)
        return self.is_public or bool(
            self.api_key or self.api_secret or self.webhook_secret or ai_endpoint
        )


# Concerns are deliberately distinct: the admin pages filter on these sets.
LEAD_PROVIDER_KINDS = frozenset({"source", "enrichment", "directory", "lead", "custom"})
AI_PROVIDER_KINDS = frozenset({"llm", "ai"})
PAYMENT_PROVIDER_KINDS = frozenset({"payment", "billing"})
EMAIL_PROVIDER_KINDS = frozenset({"email", "smtp"})

# key, name, kind, category, base_url, env_key, is_public
DEFAULT_PROVIDERS: list[tuple[str, str, str, str, str | None, str | None, bool]] = [
    ("apollo", "Apollo", "source", "Lead data", "https://api.apollo.io", "APOLLO_API_KEY", False),
    ("hunter", "Hunter", "enrichment", "Email verification", "https://api.hunter.io/v2", "HUNTER_API_KEY", False),
    ("skrapp", "Skrapp", "enrichment", "Email finder", "https://api.skrapp.io", "SKRAPP_API_KEY", False),
    ("tavily", "Tavily", "source", "Web search", "https://api.tavily.com", "TAVILY_API_KEY", False),
    ("serper", "Serper", "source", "Web search", "https://google.serper.dev", "SERPER_API_KEY", False),
    ("google_places", "Google Places", "source", "Local discovery", "https://places.googleapis.com/v1", "GOOGLE_PLACES_API_KEY", False),
    ("razorpay", "Razorpay", "payment", "Payments", "https://api.razorpay.com/v1", "RAZORPAY_KEY_ID", False),
    ("stripe", "Stripe", "payment", "Payments", "https://api.stripe.com/v1", "STRIPE_SECRET_KEY", False),
    ("smtp", "SMTP", "email", "Notifications", None, "SMTP_HOST", False),
    ("llm", "AI Provider", "llm", "AI scoring", None, "OPENAI_API_KEY", False),
    ("openai", "OpenAI (legacy)", "llm", "AI scoring", "https://api.openai.com/v1", "OPENAI_API_KEY", False),
    ("ollama", "Ollama (legacy)", "llm", "AI scoring", None, "OLLAMA_BASE_URL", False),
    ("openstreetmap", "OpenStreetMap / Nominatim", "source", "Free directories", "https://nominatim.openstreetmap.org", None, True),
    ("overpass", "Overpass API", "source", "Free directories", "https://overpass-api.de/api", None, True),
    ("wikidata", "Wikidata", "source", "Free directories", "https://query.wikidata.org", None, True),
    ("gleif", "GLEIF", "source", "Free directories", "https://api.gleif.org/api/v1", None, True),
]

DEFAULT_KEYS = {row[0] for row in DEFAULT_PROVIDERS}
PUBLIC_DIRECTORY_KEYS = ("openstreetmap", "overpass", "wikidata", "gleif")
NO_KEY_PROVIDER_KEYS = frozenset(PUBLIC_DIRECTORY_KEYS)


def _config_provider(row: ProviderConfig | None) -> str:
    if row is None:
        return ""
    config = row.config_json or {}
    return str(config.get("provider") or config.get("type") or "").lower()


def is_ai_provider(row: ProviderConfig) -> bool:
    if row.kind in AI_PROVIDER_KINDS:
        return True
    # Older custom AI rows used kind="custom" with a provider hint.
    return row.kind == "custom" and (
        _config_provider(row) in AI_PROVIDER_KINDS
        or row.key in {"llm", "openai", "ollama"}
        or row.key.startswith(("ai_", "llm_", "openai_", "ollama_"))
        or row.key.endswith(("_ai", "_llm"))
    )


def is_payment_provider(row: ProviderConfig) -> bool:
    return row.kind in PAYMENT_PROVIDER_KINDS or row.key in {"razorpay", "stripe"}


def is_email_provider(row: ProviderConfig) -> bool:
    return row.kind in EMAIL_PROVIDER_KINDS or row.key == "smtp"


def is_lead_provider(row: ProviderConfig) -> bool:
    return not (is_ai_provider(row) or is_payment_provider(row) or is_email_provider(row))


def provider_requires_key(row: ProviderConfig) -> bool:
    """Whether this provider genuinely needs an API key in its setup form.

    Public directories are key-less by design. A custom lead source can opt out
    explicitly with `config_json.requires_api_key = false`; every other API
    source needs a credential.
    """
    if row.is_public or row.key in NO_KEY_PROVIDER_KEYS:
        return False
    config = row.config_json or {}
    if "requires_api_key" in config:
        return bool(config.get("requires_api_key"))
    return True


def ensure_provider_defaults(db: Session) -> None:
    """Create missing system providers. Never overwrites admin-edited rows.

    Free public directories are key-less lead sources. They are created enabled
    by default; an admin can still switch any of them off in `/admin/providers`.
    """
    existing = {row.key for row in db.query(ProviderConfig).all()}
    for key, name, kind, category, base_url, env_key, is_public in DEFAULT_PROVIDERS:
        if key not in existing:
            db.add(ProviderConfig(
                key=key,
                display_name=name,
                kind=kind,
                category=category,
                base_url=base_url,
                env_key=env_key,
                is_public=is_public,
                enabled=True,
                is_custom=False,
                config_json={},
            ))
        elif is_public:
            # Public directories must stay available as lead sources by default,
            # including on databases created before they were part of the seed.
            row = db.query(ProviderConfig).filter(ProviderConfig.key == key).first()
            if row is not None and not row.is_public:
                row.is_public = True
    db.flush()


def get_provider(db: Session, key: str) -> ProviderConfig | None:
    return db.query(ProviderConfig).filter(ProviderConfig.key == key).first()


def _env_value(key: str) -> tuple[str | None, str | None, str | None, dict[str, Any], str | None, str | None]:
    """Return (api_key, base_url, model, config, api_secret, webhook_secret)."""
    mapping: dict[str, tuple[Any, Any, Any, dict[str, Any], Any, Any]] = {
        "apollo": (settings.APOLLO_API_KEY, settings.APOLLO_BASE_URL, None, {}, None, None),
        "hunter": (settings.HUNTER_API_KEY, settings.HUNTER_BASE_URL, None, {}, None, None),
        "skrapp": (settings.SKRAPP_API_KEY, settings.SKRAPP_BASE_URL, None, {}, None, None),
        "tavily": (settings.TAVILY_API_KEY, None, None, {}, None, None),
        "serper": (settings.SERPER_API_KEY, None, None, {}, None, None),
        "google_places": (settings.GOOGLE_PLACES_API_KEY, None, None, {}, None, None),
        "razorpay": (
            settings.RAZORPAY_KEY_ID,
            None,
            None,
            {"key_secret": settings.RAZORPAY_KEY_SECRET},
            settings.RAZORPAY_KEY_SECRET,
            settings.RAZORPAY_WEBHOOK_SECRET,
        ),
        # Stripe keeps its server secret in `api_key` and its publishable key in
        # `api_secret`, so the vault UI can reuse the same three-secret model.
        "stripe": (
            settings.STRIPE_SECRET_KEY,
            "https://api.stripe.com/v1",
            None,
            {"provider": "stripe"},
            settings.STRIPE_PUBLISHABLE_KEY,
            settings.STRIPE_WEBHOOK_SECRET,
        ),
        "smtp": (
            settings.SMTP_PASSWORD,
            None,
            None,
            {
                "host": settings.SMTP_HOST,
                "port": settings.SMTP_PORT,
                "user": settings.SMTP_USER,
                "from": settings.SMTP_FROM,
                "tls": settings.SMTP_TLS,
            },
            None,
            None,
        ),
        "llm": (settings.OPENAI_API_KEY, None, settings.OPENAI_MODEL, {"provider": settings.LLM_PROVIDER}, None, None),
        "openai": (
            settings.OPENAI_API_KEY,
            "https://api.openai.com/v1",
            settings.OPENAI_MODEL,
            {"provider": "openai"},
            None,
            None,
        ),
        "ollama": (
            None,
            settings.OLLAMA_BASE_URL,
            settings.OLLAMA_MODEL,
            {"provider": "ollama"},
            None,
            None,
        ),
    }
    values = mapping.get(key, (None, None, None, {}, None, None))
    api_key, base_url, model, config, api_secret, webhook_secret = values
    return api_key, base_url, model, config, api_secret, webhook_secret


def resolve_provider(db: Session | None, key: str) -> ProviderSnapshot:
    """Resolve a provider with explicit DB values winning over `.env`.

    A row with `enabled=False` disables both stored values and the env fallback
    so an admin can switch a provider off without editing deployment secrets.
    """
    row = get_provider(db, key) if db is not None else None
    env_api_key, env_base_url, env_model, env_config, env_api_secret, env_webhook_secret = _env_value(key)

    if row and not row.enabled:
        # The disabled row wins over .env on purpose.
        return ProviderSnapshot(
            key=row.key,
            name=row.display_name,
            kind=row.kind,
            enabled=False,
            is_public=False,
            is_default=bool(row.is_default),
            base_url=row.base_url,
            model=row.model,
            config={},
        )

    if row:
        db_api_key = decrypt_secret(row.secret_ciphertext)
        db_api_secret = decrypt_secret(row.secondary_secret_ciphertext)
        db_webhook_secret = decrypt_secret(row.webhook_secret_ciphertext)
        db_config = dict(row.config_json or {})
        config = dict(env_config)
        config.update(db_config)  # explicit DB config values win key-by-key
        api_key = db_api_key or env_api_key
        api_secret = db_api_secret or env_api_secret
        webhook_secret = db_webhook_secret or env_webhook_secret
        has_any_value = bool(
            api_key or api_secret or webhook_secret or row.is_public or row.base_url or row.model or config
        )
        return ProviderSnapshot(
            key=row.key,
            name=row.display_name,
            kind=row.kind,
            enabled=has_any_value,
            is_public=bool(row.is_public),
            is_default=bool(row.is_default),
            base_url=row.base_url or env_base_url,
            model=row.model or env_model,
            api_key=api_key,
            api_secret=api_secret,
            webhook_secret=webhook_secret,
            config=config,
        )

    return ProviderSnapshot(
        key=key,
        name=key.replace("_", " ").title(),
        kind="custom" if key not in DEFAULT_KEYS else next(
            default[2] for default in DEFAULT_PROVIDERS if default[0] == key
        ),
        enabled=bool(
            env_api_key or env_api_secret or env_webhook_secret or env_config or key in PUBLIC_DIRECTORY_KEYS
        ),
        is_public=key in PUBLIC_DIRECTORY_KEYS,
        base_url=env_base_url,
        model=env_model,
        api_key=env_api_key,
        api_secret=env_api_secret,
        webhook_secret=env_webhook_secret,
        config=env_config,
    )


def resolve_provider_map(
    db: Session | None, org_id: int | None = None
) -> dict[str, ProviderSnapshot]:
    """Resolve all system providers, including no-key public directories.

    With `KEY_MODE=byo` and an entitled tenant, encrypted org secrets override
    platform API keys for matching provider keys.
    """
    if db is not None:
        ensure_provider_defaults(db)
        keys = set(DEFAULT_KEYS) | {row.key for row in db.query(ProviderConfig.key).all()}
    else:
        keys = set(DEFAULT_KEYS)
    result = {key: resolve_provider(db, key) for key in keys}

    from app.services import byo

    tenant_keys = byo.org_provider_keys(db, org_id)
    if not tenant_keys:
        return result
    for key, api_key in tenant_keys.items():
        snapshot = result.get(key)
        if snapshot is None:
            # Agency tenants may store keys for custom providers by name.
            result[key] = ProviderSnapshot(
                key=key,
                name=key.replace("_", " ").title(),
                kind="custom",
                enabled=True,
                is_public=False,
                is_default=False,
                api_key=api_key,
            )
            continue
        result[key] = replace(snapshot, api_key=api_key, enabled=True)
    return result


def resolve_default_llm(db: Session | None) -> ProviderSnapshot | str:
    """Return the configured default AI provider, or a legacy provider name.

    Any enabled/configured AI provider can act as the default; a row explicitly
    marked `is_default` wins. `.env` (openai/ollama/none) remains the final
    fallback so existing installations keep working.
    """
    if db is not None:
        rows = [
            row for row in db.query(ProviderConfig).all()
            if is_ai_provider(row)
        ]
        rows.sort(key=lambda row: (not bool(row.is_default), row.key == "llm", row.id or 0))
        for row in rows:
            snap = resolve_provider(db, row.key)
            if snap.enabled and snap.configured:
                return snap
        legacy = resolve_provider(db, "llm")
        if legacy.enabled and legacy.configured:
            return legacy

    if settings.LLM_PROVIDER in {"openai", "ollama"}:
        return settings.LLM_PROVIDER
    return "none"


_AI_ROTATION: dict[tuple[str, ...], int] = {}
_AI_ROTATION_LOCK = threading.Lock()


def ai_provider_pool(db: Session | None) -> list[ProviderSnapshot]:
    """All enabled, configured AI providers. The default is always first."""
    if db is None:
        return []
    rows = [row for row in db.query(ProviderConfig).all() if is_ai_provider(row)]
    rows.sort(key=lambda row: (not bool(row.is_default), row.key == "llm", row.id or 0))
    pool: list[ProviderSnapshot] = []
    for row in rows:
        snap = resolve_provider(db, row.key)
        if snap.enabled and snap.configured:
            pool.append(snap)
    if not pool:
        legacy = resolve_provider(db, "llm")
        if legacy.enabled and legacy.configured:
            pool.append(legacy)
    return pool


def ai_provider_candidates(db: Session | None = None, *, rotate: bool = True) -> list[ProviderSnapshot | str]:
    """Ordered AI providers for one call, with failover candidates after it.

    The admin UI exposes exactly one editable provider. If more providers are
    present in the vault (API/legacy installs), each call rotates across the
    configured pool and the remaining providers are available as fallbacks.
    Rotation is per running process and keyed by the exact pool order.
    """
    pool = ai_provider_pool(db)
    if not pool:
        return [resolve_default_llm(db)]
    if len(pool) == 1 or not rotate:
        return pool
    signature = tuple(item.key for item in pool)
    with _AI_ROTATION_LOCK:
        if len(_AI_ROTATION) > 64:
            _AI_ROTATION.clear()
        index = _AI_ROTATION.get(signature, 0) % len(pool)
        _AI_ROTATION[signature] = index + 1
    return pool[index:] + pool[:index]


def resolve_ai_provider(db: Session | None = None, *, rotate: bool = True) -> ProviderSnapshot | str:
    """Return the AI provider that should handle the next call."""
    return ai_provider_candidates(db, rotate=rotate)[0]


def resolve_billing_provider(
    db: Session | None, *, provider_key: str | None = None
) -> ProviderSnapshot:
    """Return a payment gateway snapshot.

    `provider_key` is used by the gateway setup page to inspect each configured
    gateway independently. Without it, the explicitly marked default wins; if
    neither gateway is marked, Razorpay remains the historical default so old
    installations keep working.
    """
    key = provider_key or "razorpay"
    if db is not None and not provider_key:
        rows = [row for row in db.query(ProviderConfig).all() if is_payment_provider(row)]
        rows.sort(key=lambda row: (not bool(row.is_default), row.key != "razorpay", row.id or 0))
        if rows:
            key = rows[0].key
    return resolve_provider(db, key)


_SECRET_CONFIG_KEYS = {"key_secret", "api_secret", "secret", "password", "webhook_secret"}


def _safe_config(row: ProviderConfig) -> dict[str, Any]:
    """Expose editable config only; secrets live in encrypted columns.

    Masked values must never round-trip through a form and overwrite real
    configuration, so secret-looking keys are omitted from admin views.
    """
    return {
        key: value
        for key, value in (row.config_json or {}).items()
        if key.lower() not in _SECRET_CONFIG_KEYS
    }


def provider_view(row: ProviderConfig) -> dict[str, Any]:
    """Serialize a provider row without exposing encrypted secret values."""
    plaintext = decrypt_secret(row.secret_ciphertext)
    secondary = decrypt_secret(row.secondary_secret_ciphertext)
    webhook = decrypt_secret(row.webhook_secret_ciphertext)
    env_api_key, _, _, _, _, _ = _env_value(row.key)
    is_public = bool(row.is_public or row.key in NO_KEY_PROVIDER_KEYS)
    requires_key = provider_requires_key(row)
    key_source = "public" if is_public else ("vault" if plaintext else ("env" if env_api_key else "none"))
    is_configured = is_public or not requires_key or bool(plaintext or env_api_key)
    last_status = row.last_test_status or ""

    if not row.enabled:
        status_state = "disabled"
        status_label = "Disabled"
    elif requires_key and not is_configured:
        status_state = "needs_key"
        status_label = "Needs API key"
    elif last_status == "failed":
        status_state = "failed"
        status_label = "Test failed"
    else:
        status_state = "ready"
        status_label = "Active & Ready"

    return {
        "id": row.id,
        "key": row.key,
        "name": row.display_name,
        "kind": row.kind,
        "category": row.category,
        "enabled": row.enabled,
        "is_custom": row.is_custom,
        "is_public": is_public,
        "requires_key": requires_key,
        "requires_api_key": requires_key,
        "is_configured": is_configured,
        "is_ready": bool(row.enabled and is_configured and status_state == "ready"),
        "key_source": key_source,
        "status_state": status_state,
        "status_label": status_label,
        "is_default": bool(row.is_default),
        "base_url": row.base_url or "",
        "model": row.model or "",
        "env_key": row.env_key or "",
        "config_json": _safe_config(row),
        "has_secret": bool(plaintext or env_api_key),
        "has_db_secret": bool(plaintext),
        "has_env_secret": bool(env_api_key),
        "secret_mask": mask_secret(plaintext) if plaintext else ("Configured via .env" if env_api_key else "Not configured"),
        "has_api_secret": bool(secondary),
        "api_secret_mask": mask_secret(secondary),
        "has_webhook_secret": bool(webhook),
        "webhook_secret_mask": mask_secret(webhook),
        "last_test_status": last_status,
        "last_test_message": row.last_test_message or "",
        "last_tested_at": row.last_tested_at.strftime("%b %d, %H:%M") if row.last_tested_at else "",
    }
