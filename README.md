# LeadForge

> **Powered by SSP** — Multi-tenant B2B lead discovery, enrichment, and AI scoring platform.

**Turn one natural-language query or guided ICP filter set into a deduplicated, enriched, and AI-scored lead list.**

LeadForge combines a FastAPI web application, an embedded Postgres-backed worker queue (`SELECT ... FOR UPDATE SKIP LOCKED`), encrypted credential management, dual payment gateways (Razorpay + Stripe), a full Site CMS + Markdown Blog Studio, and strict role isolation across **System Owners**, **Tenant Owners**, and **Team Members**.

![LeadForge Landing](docs/screenshots/01-landing.png)

---

## Key Capabilities

- **Guided + Natural-Language Lead Search Studio (`/searches`)** — Combine plain-English queries (`"India fintech startups whose founders do manual reporting"`) with guided ICP filters (Role/Title, Location, Industry, Company Size), target lead presets (`10` / `25` / `50` / `100`), credit metering bar, recurring schedules, scoped search filters, and one-click re-runs.
- **Multi-Source Fan-Out & Custom REST Connectors** — Runs enabled discovery sources concurrently (Serper, Tavily, Google Places, custom SSRF-validated HTTPS REST endpoints, plus key-less public directories like OpenStreetMap/Nominatim, Overpass, Wikidata, and GLEIF).
- **Waterfall Email Enrichment & AI Scoring** — Merges and deduplicates prospects by email/LinkedIn, runs the **Apollo → Hunter → Skrapp** enrichment waterfall, and scores leads (`0–100`, Hot/Warm/Cold tiers, pain point, fit reasoning, and Pro outreach openers) using OpenAI-compatible or Ollama providers with automatic rotation/failover.
- **Strict Role Isolation (`/dashboard`, `/team`, `/billing/portal`, `/admin`)**:
  - **System Owner (`/admin`)** — Platform operations console, cross-org Lead Search & Explorer, Jobs Monitor & Inspector, Plans, Data Connections (Vault), AI Engine, Gateway Setup, Plan-Bound Payments, Site CMS, Article Studio, Notifications, and Audit Log.
  - **Tenant Owner** — Manages workspace searches, leads, CSV/XLSX exports, team seat invitations, and plan-bound billing.
  - **Team Member** — Runs searches, tracks live jobs, updates/exports workspace leads, and views their team/workspace admin; completely isolated from billing, plan upgrades, seat mutations, and `/admin`.
- **Plan-Bound Payments (Razorpay & Stripe)** — Subscriptions, invoices, and webhook verification bind directly to `Plan` rows (`payments.plan_id`) with idempotent credit grants (no separate credit wallet or package clutter).
- **Encrypted Provider Vault & SSRF Defense** — API credentials and webhook secrets are Fernet-encrypted at rest, masked in all GET responses, hold-to-reveal audited, and protected by `validate_external_url` against `localhost`, private/loopback/link-local IPs, and non-HTTPS lead-source endpoints.
- **8 Automated Email Templates (`/admin/notifications`)** — Theme-aware HTML & plain-text lifecycle emails for `welcome_signup`, `password_reset`, `team_invite`, `job_done`, `job_failed`, `subscription_activated`, `payment_receipt`, and `payment_failed`.
- **CMS, Article Studio & SEO/GEO** — Live-editable landing copy, Markdown blog studio with live preview & SEO checklist, Schema.org JSON-LD, `robots.txt`, `sitemap.xml`, and `llms.txt`.

---

## Visual Tour

### Workspace & Lead Discovery (Member / Owner)

| Member Dashboard | Guided Lead Search Studio |
|---|---|
| ![Member Dashboard](docs/screenshots/02-member-dashboard.png) | ![Lead Search Studio](docs/screenshots/03-lead-search-studio.png) |

| Leads Workspace & 1-Row Bulk Actions | Owner Billing & Plan Portal |
|---|---|
| ![Leads Workspace](docs/screenshots/04-leads-workspace.png) | ![Owner Billing Portal](docs/screenshots/12-owner-billing.png) |

### System Owner Console (`/admin`)

| Operations Overview | Admin Lead Search & Explorer |
|---|---|
| ![Admin Overview](docs/screenshots/05-admin-overview.png) | ![Admin Lead Search](docs/screenshots/06-admin-lead-search.png) |

| Data Connections & Lead Sources Vault | AI Engine Configuration |
|---|---|
| ![Data Connections](docs/screenshots/07-admin-lead-sources.png) | ![AI Engine](docs/screenshots/08-admin-ai-engine.png) |

| Plan-Bound Payments | Notifications & 8 Email Templates | Article Studio |
|---|---|---|
| ![Admin Payments](docs/screenshots/09-admin-payments.png) | ![Admin Notifications](docs/screenshots/10-admin-notifications.png) | ![Article Studio](docs/screenshots/11-blog-studio.png) |

---

## Architecture & Pipeline

```text
User Query / ICP Filters (POST /searches or POST /admin/lead-search/run)
  │
  ▼
Queued Job (PostgreSQL FOR UPDATE SKIP LOCKED via app/worker.py)
  ├─► search & plan           → LLM-structured LeadPlan or rule-based fallback
  ├─► asyncio.gather(sources) → Serper, Tavily, Places, Public dirs, CustomRESTSource
  ├─► merge                   → Cross-source + org-level deduplication
  ├─► enrich waterfall        → Apollo → Hunter → Skrapp
  ├─► reserve & deliver       → Atomic per-lead credit reservation
  └─► score                   → 0–100 score, tier (hot/warm/cold), pain point, opener
  │
  ▼
Delivered Leads (leads table) → Live HTMX Job View + CSV/XLSX Export + job_done Email
```

- **No Redis, Celery, Selenium, or Node required** at runtime — the FastAPI lifespan starts the embedded background worker automatically unless `LF_DISABLE_EMBEDDED_WORKER=1`.
- Further documentation: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/ADMIN.md](docs/ADMIN.md), [docs/DEPLOY.md](docs/DEPLOY.md), [DECISIONS.md](DECISIONS.md).

---

## Quick Start (Local Development — Windows / Python 3.11+)

```powershell
# 1) Create & activate virtual environment
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2) Configure environment
copy .env.example .env

# 3) Start embedded PostgreSQL on port 54320 (exits cleanly while Postgres stays running)
python scripts/dev_db.py

# 4) Run database migrations and seed accounts, plans, CMS, and templates
python -m alembic upgrade head
python -m scripts.seed

# 5) Optional: populate demo leads, jobs, searches, and payment rows
python -m scripts.demo_data
python -m scripts.seed_demo_payments

# 6) Start LeadForge (includes built-in background worker)
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000> (health check: <http://127.0.0.1:8000/healthz>).

### Docker Quick Start (no local Postgres install)

Use this when you only have Docker and do not want a host-level database:

```powershell
# 1) Create the local environment file
copy .env.example .env

# 2) Set a database password in .env (any local-only value works), then start
docker compose up -d --build

# 3) Follow startup (migrations, seed, demo data)
docker compose logs -f web
```

Open <http://localhost:8000>. For local demos keep `APP_ENV=dev` in `.env`: the seed step then creates the demo tenant accounts and sample data. With `APP_ENV=prod` the seeder intentionally skips demo tenants, blog samples, and demo payments, so only the system owner is created.

### Seeded Demo Accounts (`/auth/login`)

| Role | Email | Password | Landing Route |
|---|---|---|---|
| System Owner | `admin@leadforge.local` | `AdminPass123!` | `/admin` |
| Tenant Owner | `owner@leadforge.local` | `OwnerPass123!` | `/dashboard` |
| Team Member | `member@leadforge.local` | `TeamPass123!` | `/dashboard` |

> Demo credentials can be overridden before seeding via `.env` (`ADMIN_EMAIL`, `ADMIN_PASSWORD`, `LF_DEMO_OWNER_EMAIL`, `LF_DEMO_MEMBER_EMAIL`). Change all credentials and generate a strong `SECRET_KEY` before deploying.

---

## Core Routes

| Surface | Endpoints |
|---|---|
| **Public & SEO/GEO** | `/`, `/pricing`, `/privacy`, `/terms`, `/blog`, `/blog/{slug}`, `/robots.txt`, `/sitemap.xml`, `/llms.txt`, `/healthz` |
| **Authentication** | `/auth/login`, `/auth/signup`, `/auth/forgot`, `/auth/reset`, `POST /auth/logout` |
| **Workspace (Owner & Member)** | `/dashboard`, `/searches`, `POST /searches`, `POST /searches/{id}/rerun`, `/jobs/{id}`, `/jobs/{id}/status`, `POST /jobs/{id}/cancel`, `/leads`, `POST /leads/bulk`, `/leads/export?fmt=csv\|xlsx`, `/team` |
| **Tenant Owner Only** | `POST /team/add`, `POST /team/{id}/remove`, `/billing/portal`, `POST /billing/subscribe`, `POST /billing/checkout`, `POST /billing/checkout/verify`, `/billing/checkout/stripe`, `POST /billing/webhook`, `POST /billing/webhook/stripe` |
| **REST API (Pro)** | `POST /api/v1/searches`, `GET /api/v1/leads` |
| **Admin Console** | `/admin`, `/admin/users`, `/admin/jobs`, `/admin/jobs/{id}`, `POST /admin/jobs/{id}/retry\|cancel`, `POST /admin/jobs/clear`, `/admin/lead-search`, `POST /admin/lead-search/run`, `/admin/lead-search/export`, `/admin/plans`, `/admin/providers`, `POST /admin/providers/{id}/toggle`, `/admin/ai-providers`, `/admin/payment-providers`, `/admin/payments`, `/admin/payments/{id}`, `/admin/cms`, `/admin/blog`, `/admin/notifications`, `/admin/audit` |

---

## Configuration

Full reference: [.env.example](.env.example). Database-stored settings in `/admin/providers`, `/admin/ai-providers`, `/admin/payment-providers`, and `/admin/notifications` override `.env` fallbacks (and disabling a row blocks `.env` fallback intentionally).

| Group | Variables |
|---|---|
| **App & Security** | `APP_NAME`, `APP_ENV`, `SECRET_KEY`, `BASE_URL`, `PORT`, `CSRF_ENFORCE`, `SECURITY_HEADERS_ENABLED`, `PII_LOG_REDACTION` |
| **Database & Worker** | `DATABASE_URL`, `DB_POOL_SIZE`, `LF_DISABLE_EMBEDDED_WORKER`, `STALE_JOB_MINUTES`, `SOURCE_CONCURRENCY`, `ENRICH_CONCURRENCY` |
| **AI Engine** | `LLM_PROVIDER`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_STRONG_MODEL`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `LLM_TIMEOUT` |
| **Discovery & Enrichment** | `SERPER_API_KEY`, `TAVILY_API_KEY`, `GOOGLE_PLACES_API_KEY`, `APOLLO_API_KEY`, `HUNTER_API_KEY`, `SKRAPP_API_KEY` |
| **Email & Gateways** | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TLS`, `RAZORPAY_*`, `STRIPE_*` |

---

## Verification & Testing

Run the full automated test suite (uses embedded PostgreSQL via `pgserver`):

```powershell
python -m pytest -v
```

Latest verified suite: **145 passed** across core pipeline, multi-tenant isolation, dual payment gateways, SSRF & provider vault security, notifications, CMS/SEO, privacy/DSAR, ops readiness, worker resilience, and end-to-end Member & Admin UI flows.

---

## Deployment

- **Docker Compose:** Configure `.env` (`APP_ENV=prod`, 32+ char `SECRET_KEY`, public `BASE_URL`, database & gateway secrets) and run `docker compose --env-file .env up -d --build`. Validate production readiness with `python scripts/launch_readiness.py`.
- **Managed PaaS (Render / Railway):** `Procfile` and `render.yaml` run migrations (`alembic upgrade head && python -m scripts.seed`) and serve the FastAPI app + worker.
- **Ubuntu VPS:** See [docs/DEPLOY.md](docs/DEPLOY.md), [docs/PRODUCTION_CHECKLIST.md](docs/PRODUCTION_CHECKLIST.md), [scripts/setup_vps.sh](scripts/setup_vps.sh), [scripts/update.sh](scripts/update.sh), and [scripts/rollback.sh](scripts/rollback.sh).

---

## Project Structure

```text
LeadForge/
├── alembic/                 # Database migrations
├── app/
│   ├── auth/                # Login, signup, reset, CSRF & role dependencies
│   ├── models/              # SQLAlchemy 2 models
│   ├── routers/             # Public, workspace, billing, team, admin, CMS & API routes
│   ├── schemas/             # Pydantic validation schemas
│   ├── services/            # Pipeline (planner, sources/, enrich, score), vault, payments, CMS, SEO, notifications
│   ├── static/css/          # Theme tokens & responsive UI styles
│   ├── templates/           # Jinja2 layouts, workspace views, admin console & email previews
│   ├── db.py                # Engine, session & startup schema updates
│   ├── main.py              # FastAPI app, worker lifecycle & error handlers
│   └── worker.py            # Postgres job queue & recurring saved-search runner
├── docs/
│   └── screenshots/         # Real UI screenshots captured from the running portal
├── scripts/                 # dev_db, seed, demo_data, seed_demo_payments, VPS & readiness helpers
├── tests/                   # Pytest suite (core, routes, gateways, CMS & role/UI flows)
├── requirements.txt
└── README.md
```

---

**Powered by SSP**
