from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env",),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # App
    APP_NAME: str = "LeadForge"
    APP_ENV: Literal["dev", "prod"] = "dev"
    SECRET_KEY: str = Field(default="change-me-in-prod", min_length=16)
    BASE_URL: str = "http://127.0.0.1:8000"
    PORT: int = 8000
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: Literal["text", "json"] = "text"
    SENTRY_DSN: str | None = None
    SENTRY_TRACES_SAMPLE_RATE: float = 0.0
    CSRF_ENFORCE: bool = True
    SECRET_KEY_PREVIOUS: str | None = None
    SECURITY_HEADERS_ENABLED: bool = True
    PII_LOG_REDACTION: bool = True

    # Phase 4 — privacy/compliance (configuration only; no prod code edits)
    DATA_REGION: str = "us-east"
    LAUNCH_REGIONS: str = ""
    DPA_SIGNED: bool = False
    DPIA_SIGNED: bool = False
    SUBPROCESSORS_URL: str = ""
    PRIVACY_EMAIL: str = "privacy@leadforge.local"
    SALES_EMAIL: str = "sales@leadforge.local"
    DSAR_SLA_DAYS: int = 30

    # Database
    DATABASE_URL: str = "postgresql+psycopg2://postgres:postgres@127.0.0.1:5432/leadforge"
    DB_POOL_SIZE: int = 5

    # LLM
    LLM_PROVIDER: Literal["openai", "ollama", "none"] = "none"
    OPENAI_API_KEY: str | None = None
    OPENAI_MODEL: str = "gpt-4o-mini"
    OPENAI_STRONG_MODEL: str = "gpt-4o"
    OLLAMA_BASE_URL: str = "http://127.0.0.1:11434"
    OLLAMA_MODEL: str = "qwen2.5:7b"
    LLM_TIMEOUT: int = 60
    LLM_MAX_RETRIES: int = 3

    # Pipeline performance (Phase 2)
    SOURCE_CONCURRENCY: int = 6
    ENRICH_CONCURRENCY: int = 8
    LLM_CONCURRENCY: int = 4
    DOMAIN_CACHE_TTL_SECONDS: int = 900
    HTTP_TIMEOUT: float = 20.0

    # Sources
    APOLLO_API_KEY: str | None = None
    APOLLO_BASE_URL: str = "https://api.apollo.io"
    HUNTER_API_KEY: str | None = None
    HUNTER_BASE_URL: str = "https://api.hunter.io/v2"
    SKRAPP_API_KEY: str | None = None
    SKRAPP_BASE_URL: str = "https://api.skrapp.io"
    TAVILY_API_KEY: str | None = None
    SERPER_API_KEY: str | None = None
    GOOGLE_PLACES_API_KEY: str | None = None

    # Email (SMTP)
    SMTP_HOST: str | None = None
    SMTP_PORT: int = 587
    SMTP_USER: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_FROM: str = "noreply@leadforge.local"
    SMTP_TLS: bool = True

    # Billing (Razorpay + Stripe)
    RAZORPAY_KEY_ID: str | None = None
    RAZORPAY_KEY_SECRET: str | None = None
    RAZORPAY_WEBHOOK_SECRET: str | None = None
    RAZORPAY_MODE: Literal["test", "live"] = "test"
    STRIPE_SECRET_KEY: str | None = None
    STRIPE_PUBLISHABLE_KEY: str | None = None
    STRIPE_WEBHOOK_SECRET: str | None = None
    STRIPE_MODE: Literal["test", "live"] = "test"

    # Key mode
    KEY_MODE: Literal["platform", "byo"] = "platform"

    # LeadOps integration
    LEADOPS_URL: str | None = None
    LEADOPS_TOKEN: str | None = None

    # Webhook
    WEBHOOK_TIMEOUT: int = 10

    # Credits / trial / billing
    TRIAL_CREDITS: int = 25
    TRIAL_DAYS: int = 14
    PAYMENT_GRACE_DAYS: int = 7
    TRIAL_ABUSE_ENFORCE: bool = False

    # Admin seed
    ADMIN_EMAIL: str | None = None
    ADMIN_PASSWORD: str | None = None
    ADMIN_NAME: str = "Admin"

    # Rate limiting
    RATE_LIMIT_JOBS_PER_HOUR: int = 20
    RATE_LIMIT_AUTH_PER_HOUR: int = 15
    TRUSTED_PROXY_CIDRS: str = ""  # Comma-separated CIDRs/IPs trusted to set X-Forwarded-For
    # Workspace API keys: cap on concurrently active (non-revoked) keys per org.
    API_KEYS_MAX_ACTIVE: int = 10

    # Phase 5 — production operations (configuration only; no prod code edits)
    LF_DISABLE_EMBEDDED_WORKER: bool = False
    METRICS_TOKEN: str | None = None
    READYZ_REQUIRE_MIGRATIONS: bool = True
    ALEMBIC_HEAD: str = "m6n7o8p9q0r1"
    STALE_JOB_MINUTES: int = 15
    ALERT_COST_PER_LEAD_USD: float = 0.12
    RESTORE_TEST_DB_URL: str | None = None

    @model_validator(mode="after")
    def _enforce_canonical_trial(self) -> "Settings":
        # The launch promise is fixed: 14 days, 25 credits, no card. Never let a
        # stale deployment env silently ship a weaker trial.
        self.TRIAL_CREDITS = max(25, int(self.TRIAL_CREDITS))
        self.TRIAL_DAYS = max(14, int(self.TRIAL_DAYS))
        return self

    @model_validator(mode="after")
    def _reject_insecure_production_defaults(self) -> "Settings":
        if not self.is_prod:
            return self
        weak_secrets = {
            "change-me-in-prod",
            "test-secret-key-do-not-use-in-prod-32chars",
        }
        if self.SECRET_KEY in weak_secrets or len(self.SECRET_KEY) < 32:
            raise ValueError(
                "SECRET_KEY must be a unique high-entropy value of at least 32 characters in prod"
            )
        if self.DATABASE_URL.startswith("postgresql+psycopg2://postgres:postgres@127.0.0.1"):
            raise ValueError("DATABASE_URL must not use the local development default in prod")
        if not self.BASE_URL.startswith("https://"):
            raise ValueError("BASE_URL must use HTTPS in prod")
        if self.ADMIN_PASSWORD and self.ADMIN_PASSWORD in {
            "AdminPass123!",
            "admin",
            "password",
        }:
            raise ValueError("Weak ADMIN_PASSWORD is not allowed in prod")
        return self

    @model_validator(mode="after")
    def _enforce_regional_privacy_signoff(self) -> "Settings":
        if not self.is_prod:
            return self
        regions = {
            part.strip().lower()
            for part in self.LAUNCH_REGIONS.split(",")
            if part.strip()
        }
        restricted = regions & {"eu", "uk", "eu-uk", "europe", "gb"}
        if restricted and not self.DPIA_SIGNED:
            raise ValueError(
                "EU/UK launch requires DPIA_SIGNED=true after legal sign-off"
            )
        if restricted and not self.DPA_SIGNED:
            raise ValueError(
                "EU/UK launch requires DPA_SIGNED=true after the customer DPA is executed"
            )
        if self.SECRET_KEY_PREVIOUS and self.SECRET_KEY_PREVIOUS == self.SECRET_KEY:
            raise ValueError("SECRET_KEY_PREVIOUS must differ from SECRET_KEY")
        return self

    @property
    def is_prod(self) -> bool:
        return self.APP_ENV == "prod"

    @property
    def cookie_secure(self) -> bool:
        return self.is_prod


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
