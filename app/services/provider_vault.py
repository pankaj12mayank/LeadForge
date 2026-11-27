"""System provider vault.

Providers are stored in `provider_configs`. Secrets are encrypted and are only
decrypted inside this module or the connection tester. Everywhere else uses a
`ProviderSnapshot`, which can safely carry a resolved key for a single job.
"""

from __future__ import annotations

from dataclasses import dataclass, field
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
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    config: dict[str, Any] = field(default_factory=dict)

    @property
    def configured(self) -> bool:
        return self.is_public or bool(self.api_key)


# key, name, kind, category, base_url, env_key, is_public
DEFAULT_PROVIDERS: list[tuple[str, str, str, str, str | None, str | None, bool]] = [
    ("apollo", "Apollo", "source", "Lead data", "https://api.apollo.io", "APOLLO_API_KEY", False),
    ("hunter", "Hunter", "enrichment", "Email verification", "https://api.hunter.io/v2", "HUNTER_API_KEY", False),
    ("skrapp", "Skrapp", "enrichment", "Email finder", "https://api.skrapp.io", "SKRAPP_API_KEY", False),
    ("tavily", "Tavily", "source", "Web search", "https://api.tavily.com", "TAVILY_API_KEY", False),
    ("serper", "Serper", "source", "Web search", "https://google.serper.dev", "SERPER_API_KEY", False),
    ("google_places", "Google Places", "source", "Local discovery", "https://places.googleapis.com/v1", "GOOGLE_PLACES_API_KEY", False),
    ("razorpay", "Razorpay", "billing", "Payments", "https://api.razorpay.com/v1", "RAZORPAY_KEY_ID", False),
    ("smtp", "SMTP", "email", "Notifications", None, "SMTP_HOST", False),
    ("llm", "AI Provider", "llm", "AI scoring", None, "OPENAI_API_KEY", False),
    ("openstreetmap", "OpenStreetMap / Nominatim", "source", "Free directories", "https://nominatim.openstreetmap.org", None, True),
    ("overpass", "Overpass API", "source", "Free directories", "https://overpass-api.de/api", None, True),
    ("wikidata", "Wikidata", "source", "Free directories", "https://query.wikidata.org", None, True),
    ("gleif", "GLEIF", "source", "Free directories", "https://api.gleif.org/api/v1", None, True),
]


def ensure_provider_defaults(db: Session) -> None:
    """Create missing system providers. Never overwrites admin-edited rows."""
    existing = {row.key for row in db.query(ProviderConfig).all()}
    for key, name, kind, category, base_url, env_key, is_public in DEFAULT_PROVIDERS:
        if key in existing:
            continue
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
    db.flush()


def get_provider(db: Session, key: str) -> ProviderConfig | None:
    return db.query(ProviderConfig).filter(ProviderConfig.key == key).first()


def _env_value(key: str) -> tuple[str | None, str | None, str | None, dict[str, Any]]:
    """Return (api_key, base_url, model, config) from legacy environment fallbacks."""
    mapping: dict[str, tuple[Any, Any, Any, dict[str, Any]]] = {
        "apollo": (settings.APOLLO_API_KEY, settings.APOLLO_BASE_URL, None, {}),
        "hunter": (settings.HUNTER_API_KEY, settings.HUNTER_BASE_URL, None, {}),
        "skrapp": (settings.SKRAPP_API_KEY, settings.SKRAPP_BASE_URL, None, {}),
        "tavily": (settings.TAVILY_API_KEY, None, None, {}),
        "serper": (settings.SERPER_API_KEY, None, None, {}),
        "google_places": (settings.GOOGLE_PLACES_API_KEY, None, None, {}),
        "razorpay": (settings.RAZORPAY_KEY_ID, None, None, {"key_secret": settings.RAZORPAY_KEY_SECRET}),
        "smtp": (settings.SMTP_PASSWORD, None, None, {
            "host": settings.SMTP_HOST,
            "port": settings.SMTP_PORT,
            "user": settings.SMTP_USER,
            "from": settings.SMTP_FROM,
            "tls": settings.SMTP_TLS,
        }),
        "llm": (settings.OPENAI_API_KEY, None, settings.OPENAI_MODEL, {"provider": settings.LLM_PROVIDER}),
    }
    values = mapping.get(key, (None, None, None, {}))
    api_key, base_url, model, config = values
    return api_key, base_url, model, config


def resolve_provider(db: Session | None, key: str) -> ProviderSnapshot:
    """Resolve a provider from DB first, then .env fallback.

    A row with `enabled=False` disables both the stored key and the env
    fallback, so an admin can switch a provider off without editing `.env`.
    """
    row = get_provider(db, key) if db is not None else None
    if row:
        if not row.enabled:
            # A disabled vault row wins over .env so admins can switch a
            # provider off without touching deployment secrets.
            return ProviderSnapshot(
                key=row.key,
                name=row.display_name,
                kind=row.kind,
                enabled=False,
                is_public=False,
                base_url=row.base_url,
                model=row.model,
                config={},
            )
        secret = decrypt_secret(row.secret_ciphertext)
        if secret or row.is_public or not row.env_key:
            return ProviderSnapshot(
                key=row.key,
                name=row.display_name,
                kind=row.kind,
                enabled=True,
                is_public=row.is_public,
                base_url=row.base_url,
                model=row.model,
                api_key=secret,
                config=dict(row.config_json or {}),
            )

    api_key, base_url, model, config = _env_value(key)
    name = row.display_name if row else key.replace("_", " ").title()
    return ProviderSnapshot(
        key=key,
        name=name,
        kind=row.kind if row else "custom",
        enabled=bool(api_key or config),
        is_public=bool(row.is_public) if row else False,
        base_url=base_url or (row.base_url if row else None),
        model=model or (row.model if row else None),
        api_key=api_key,
        config=config,
    )


def resolve_provider_map(db: Session | None) -> dict[str, ProviderSnapshot]:
    if db is None:
        keys = [key for key, *_ in DEFAULT_PROVIDERS]
    else:
        keys = [row.key for row in db.query(ProviderConfig).all()]
    return {key: resolve_provider(db, key) for key in keys}


def provider_view(row: ProviderConfig) -> dict[str, Any]:
    """Serialize a provider row without exposing the encrypted secret."""
    plaintext = decrypt_secret(row.secret_ciphertext)
    return {
        "id": row.id,
        "key": row.key,
        "name": row.display_name,
        "kind": row.kind,
        "category": row.category,
        "enabled": row.enabled,
        "is_custom": row.is_custom,
        "is_public": row.is_public,
        "base_url": row.base_url or "",
        "model": row.model or "",
        "env_key": row.env_key or "",
        "config_json": row.config_json or {},
        "has_secret": bool(plaintext),
        "secret_mask": mask_secret(plaintext),
        "last_test_status": row.last_test_status or "",
        "last_test_message": row.last_test_message or "",
        "last_tested_at": row.last_tested_at.strftime("%b %d, %H:%M") if row.last_tested_at else "",
    }
