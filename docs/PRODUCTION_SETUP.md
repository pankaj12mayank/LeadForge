# Production setup — configuration only, no code edits

## 1. Why every phase says “PASS (local automated gate)”

“Local gate” is the **proof boundary**, not an incomplete feature label.

The automated audit proves:

- application code, routes, schemas and worker behavior,
- DB migrations on an isolated/ephemeral PostgreSQL,
- unit + integration tests with mocked provider HTTP,
- Ruff, Bandit, detect-secrets and pip-audit,
- config validators that block unsafe production values.

The audit deliberately does **not** claim:

- real Stripe money movement or real tax filing,
- real SMTP delivery,
- live lead-provider quota/billing,
- legal sign-off (DPA/DPIA/SCC),
- a 7-day soak or real customer pilot results.

Those are external account/legal/calendar dependencies. They are recorded as blockers, not faked. Everything that can be made configuration-driven is implemented so production launch needs **setup values, not source edits**.

## 2. Launch order

1. DNS + HTTPS domain (`BASE_URL` must be `https://`).
2. Managed PostgreSQL at a non-local host; run `alembic upgrade head` and `python -m scripts.seed`.
3. Set the env groups below.
4. Configure Stripe/Razorpay objects in their dashboards, then paste IDs/secrets into env or admin-managed DB rows.
5. Configure lead-provider keys and SMTP.
6. Complete legal sign-off toggles only after documents are approved.
7. Deploy web + worker; verify `/healthz`, `/readyz`, webhook delivery, one trial checkout in live mode.

### 2.1 Docker stack (no code edits)

`Dockerfile`, `docker-compose.yml`, and `.dockerignore` provide a config-first web + worker + Postgres stack. For the short operator checklist, see `docs/PRODUCTION_CHECKLIST.md`.

```powershell
copy .env.example .env
# Edit .env: APP_ENV=prod, unique SECRET_KEY, public HTTPS BASE_URL,
# URL-safe POSTGRES_PASSWORD, TRUSTED_PROXY_CIDRS, METRICS_TOKEN, Stripe/SMTP values.
docker compose --env-file .env up -d --build
docker compose --env-file .env ps
docker compose --env-file .env exec web python scripts/launch_readiness.py
```

The web container runs `alembic upgrade head && python -m scripts.seed` before `uvicorn`; the worker container runs `python -m app.worker` with `LF_DISABLE_EMBEDDED_WORKER=1`. `DATABASE_URL` is injected by Compose from `POSTGRES_*` values, so it overrides any local value in `.env`. Healthchecks cover Postgres and `/healthz`. Use your own TLS reverse proxy or platform load balancer in front of the published port; set `TRUSTED_PROXY_CIDRS` to that proxy's CIDR so `X-Forwarded-For` is honored only there.

Config readiness is checked by `python scripts/launch_readiness.py`; external launch evidence still lives in `docs/audit/VALIDATION_TRACKER.md` and cannot be faked.

## 3. Core env (required in prod)

| Env | Value rule |
|---|---|
| `APP_ENV` | `prod` |
| `SECRET_KEY` | unique high-entropy ≥32 chars |
| `SECRET_KEY_PREVIOUS` | old key during rotation window; blank otherwise |
| `BASE_URL` | public HTTPS URL |
| `DATABASE_URL` | non-local managed Postgres URL (Compose injects this from `POSTGRES_*`) |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | Compose-only database values; password must be URL-safe |
| `DB_POOL_SIZE` | e.g. `10` |
| `LOG_LEVEL` | `INFO` / `WARN` |
| `CSRF_ENFORCE` | `true` |
| `SECURITY_HEADERS_ENABLED` | `true` |
| `PII_LOG_REDACTION` | `true` |
| `TRUSTED_PROXY_CIDRS` | proxy CIDRs allowed to set `X-Forwarded-For` for rate limiting |
| `METRICS_TOKEN` | high-entropy token; protects `/ops/metrics` |
| `LF_DISABLE_EMBEDDED_WORKER` | `1` when running a dedicated worker process |
| `ADMIN_EMAIL` | first system-owner login; set before the first seed/deploy |
| `ADMIN_PASSWORD` | strong, unique password (seed refuses weak prod values) |
| `SENTRY_DSN` | optional error tracking DSN |

Prod startup rejects weak secrets, local DB defaults, non-HTTPS `BASE_URL`, and EU/UK launch without sign-off.

When web and worker run as separate services, both must use the **same** `SECRET_KEY` (Render's `leadforge-shared` env-var group handles this). Provider credentials and webhook secrets are encrypted with a key derived from it, so a mismatched worker key silently breaks enrichment and webhook delivery.

## 4. Stripe (global primary)

Dashboard setup:

- Products/Prices: Starter, Growth, Scale; monthly **and** annual (2 months free); top-ups `$15/50`, `$49/200`, `$149/750`. Enterprise is custom-priced and uses `SALES_EMAIL`; do not create a $0 self-serve price for it.
- Enable Stripe Tax; register tax jurisdictions; configure Customer Portal.
- Webhook endpoint: `https://<domain>/billing/webhook/stripe`.
- Subscribe to: `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`, `customer.subscription.trial_will_end`, `invoice.paid`, `invoice.payment_succeeded`, `invoice.payment_failed`, `invoice.payment_action_required`.
- Replay each webhook type once to verify idempotency before opening signup.

Env:

```
STRIPE_SECRET_KEY=sk_live_...
STRIPE_PUBLISHABLE_KEY=pk_live_...
STRIPE_WEBHOOK_SECRET=whsec_...
STRIPE_MODE=live
```

Database/admin rows (no code edit): put `stripe_product_id`, `stripe_price_monthly_id`, `stripe_price_annual_id` on each published `plans` row and `stripe_price_id` on each active `credit_packages` row. The published catalog is exactly `starter` ($29), `growth` ($99), `scale` ($249) and `enterprise` (custom/Contact sales), in that order; annual mirrors are `290`, `990`, `2490` (or configured discount). Legacy `pro` is hidden from admin, pricing, portal and checkout by migration `m6n7o8p9q0r1`. Active credit packs are `pack_50` ($15), `pack_200` ($49), and `pack_750` ($149); the old INR `starter_pack`/`growth_pack`/`scale_pack` rows are deactivated by migration `l5m6n7o8p9q0`.

Optional India mirror:

```
RAZORPAY_KEY_ID=...
RAZORPAY_KEY_SECRET=...
RAZORPAY_WEBHOOK_SECRET=...
RAZORPAY_MODE=live
```

Webhook endpoint: `https://<domain>/billing/webhook`.

## 5. Email, data connections, LLM

```
SMTP_HOST=...
SMTP_PORT=587
SMTP_USER=...
SMTP_PASSWORD=...
SMTP_FROM=no-reply@<domain>
SMTP_TLS=true
```

SMTP is required for trial welcome, trial-end, dunning and password-reset delivery.

Data connections / enrichment (only those actually contracted):

```
APOLLO_API_KEY=...
HUNTER_API_KEY=...
SKRAPP_API_KEY=...
TAVILY_API_KEY=...
SERPER_API_KEY=...
GOOGLE_PLACES_API_KEY=...
LLM_PROVIDER=openai|ollama|none
OPENAI_API_KEY=...
```

`KEY_MODE=platform` uses platform keys. `KEY_MODE=byo` allows tenants on plans with `byo_keys=true` to store encrypted tenant keys via `/team/secrets`; values are Fernet-encrypted and never rendered. Commercial-use/PII/region policy remains in the internal connection registry. Per-lead origin is never rendered to member/admin UI or exports.

## 6. Compliance (Phase 4 configuration)

```
DATA_REGION=us-east
LAUNCH_REGIONS=us,ca
DPA_SIGNED=false
DPIA_SIGNED=false
SUBPROCESSORS_URL=https://<domain>/legal/subprocessors
PRIVACY_EMAIL=privacy@<domain>
DSAR_SLA_DAYS=30
```

Set `LAUNCH_REGIONS` to include `eu`/`uk` **only** after counsel sign-off; then set `DPIA_SIGNED=true` and `DPA_SIGNED=true`. Templates are in `docs/legal/`. Public pages: `/legal/dpa`, `/legal/subprocessors`.

## 7. Operations

```
LF_DISABLE_EMBEDDED_WORKER=1   # dedicated worker process
SENTRY_DSN=...
RATE_LIMIT_JOBS_PER_HOUR=20
RATE_LIMIT_AUTH_PER_HOUR=15
SOURCE_CONCURRENCY=6
ENRICH_CONCURRENCY=8
LLM_CONCURRENCY=4
HTTP_TIMEOUT=20
```

Run separate web and worker processes, health-gated deploy, encrypted backups with restore drill, and alerts for stale jobs, webhook failures, payment failures and `CostEvent` > `$0.12`/lead.

## 8. What still needs external evidence

- Stripe live-mode checkout and webhook replay against the real account.
- SMTP inbox delivery (including spam-folder check).
- Provider invoice reconciliation against `CostEvent`.
- Legal review of DPA/LIA/DPIA/SCC and signed subprocessor list.
- 7-day staging soak (calendar time).
- 100-trial / 200-lead pilot validation and 10 design partners.

These are **not code changes**; they are launch evidence and sign-offs.
