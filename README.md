# LeadForge

> **Powered by SSP** — LeadForge is built and maintained by SSP.

**Turn one sentence into a scored, verified lead list.**

LeadForge is a multi-tenant, lead-sourcing SaaS. A user types a natural-language query:

```
India fintech startups whose founders do manual reporting, 20 leads
```

LeadForge creates a job, plans the sources, runs them in parallel, merges and deduplicates the results, enriches contacts, scores every lead for fit, and shows the list in a dashboard with CSV/XLSX export.

**Surfaces:** public landing/pricing, user app, and admin panel.
**Stack:** Python 3.11 · FastAPI · PostgreSQL (SQLAlchemy 2 + Alembic) · Jinja2 + HTMX + Tailwind-like design tokens · openpyxl for export.
**No Docker, Redis, Celery, Node, or Selenium** in the runtime path.

---

## ⚡ Quick start (TL;DR)

From PowerShell in the repo root (`M:\GUC\LeadForge`), run:

```powershell
# 1) Start local Postgres (this command exits; Postgres stays running)
python scripts/dev_db.py

# 2) Create schema and seed accounts/content/demo data
python -m alembic upgrade head
python -m scripts.seed
python -m scripts.demo_data

# 3) Start the app — keep this terminal open
python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

There is **no separate worker terminal**. The background worker starts with the app and automatically fetches leads for queued searches and saved searches.

If `.env` is missing, create it first with `copy .env.example .env` and set:

```ini
DATABASE_URL=postgresql+psycopg2://postgres:@127.0.0.1:54320/postgres
BASE_URL=http://127.0.0.1:8001
PORT=8001
```

Open these URLs to check:

| URL | What you get |
|---|---|
| <http://127.0.0.1:8001> | Landing page |
| <http://127.0.0.1:8001/pricing> | Pricing |
| <http://127.0.0.1:8001/auth/login> | Login |
| <http://127.0.0.1:8001/healthz> | `ok` |

Demo logins:

| Role | Email | Password |
|---|---|---|
| System owner (admin panel) | `admin@leadforge.local` | `AdminPass123!` |
| Tenant owner (workspace, billing, team) | `owner@leadforge.local` | `OwnerPass123!` |
| Team member | `member@leadforge.local` | `TeamPass123!` |

> Using a venv? Run `venv\Scripts\Activate.ps1` first. Press `Ctrl+C` in the app terminal to stop everything.

---

## Contents

- [Quick start (TL;DR)](#-quick-start-tldr)
- [What you get](#what-you-get)
- [Quick start in detail (Windows, no Docker)](#quick-start-in-detail-windows-no-docker)
- [Demo data](#demo-data)
- [Login details](#login-details)
- [Roles & teams](#roles--teams)
- [CMS, blogs & SEO/GEO](#cms-blogs--seogeo)
- [Provider vault & notifications](#provider-vault--notifications)
- [How it works](#how-it-works)
- [Routes](#routes)
- [Configuration](#configuration)
- [Credits & plans](#credits--plans)
- [Tests](#tests)
- [Deployment](#deployment)
- [Project structure](#project-structure)
- [Notes](#notes)

---

## What you get

- **Natural-language search** — one query creates a saved search plus a background job.
- **Planner + source fan-out** — LLM-assisted or rule-based planning; configured data sources run concurrently. Free public directories (OpenStreetMap/Nominatim and Wikidata) work without any key. One failing source never fails the whole job.
- **Deduplication & enrichment** — merge by email/LinkedIn, then Apollo → Hunter → Skrapp waterfall.
- **AI scoring** — 0–100 fit score with A/B/C tiers, pain point, reason, and Pro-only opening line.
- **Live job status** — HTMX polling with progress, collector/dedupe stats, retries, and failure details.
- **Lead workspace** — search, filter, sort, bulk status updates, CSV/XLSX export (formula-injection safe).
- **Credit metering** — reserve before a job, refund unused, block on insufficient balance.
- **Admin panel** — system-owner console with overview metrics, users/orgs, jobs monitor, plan editor, audit log, professional Site CMS and blog editor.
- **Provider vault** — encrypted DB-backed credentials with masked values, hold-to-reveal, real connection tests, custom OpenAI-compatible AI provider, and no LeadOps/OpenAI/Ollama placeholder rows.
- **Notifications** — SMTP settings and editable, theme-aware email templates for password resets and job events.
- **Roles & seats** — system owner, tenant owner and team member are separate; tenant owners add teammates within plan seats, and teammates cannot change plans.
- **Full-site CMS** — admin-editable landing copy, SEO tags, GEO answers/FAQs, footer links and CTA text; changes appear on public pages immediately.
- **Blog** — admin-created Markdown articles with drafts, publishing, tags and SEO metadata; public index plus article pages.
- **SEO + GEO/AEO** — canonical/OG/Twitter tags, JSON-LD structured data, `robots.txt`, `sitemap.xml`, and `llms.txt` for AI assistants.
- **Responsive UI** — full-width desktop landing, tablet/mobile stacking, and 44px tap targets across public, user and admin screens.
- **Multi-tenant isolation** — every query is scoped to the signed-in user's organization.
- **Auth** — argon2 passwords, signed HttpOnly session cookie, CSRF-protected forms, password reset via SMTP (console-logged in dev).
- **Automatic fetching** — the app starts its own background worker; searches and saved searches run without a second terminal.

---

## Quick start in detail (Windows, no Docker)

Python 3.11+ is required. From the repo root (`M:\GUC\LeadForge`):

**One-time setup:**

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt

copy .env.example .env
```

Edit `.env` and point it at the embedded local Postgres and the chosen port:

```ini
DATABASE_URL=postgresql+psycopg2://postgres:@127.0.0.1:54320/postgres
BASE_URL=http://127.0.0.1:8001
PORT=8001
```

Then start the database, create the schema, and seed accounts/content:

```powershell
python scripts/dev_db.py
python -m alembic upgrade head
python -m scripts.seed
```

**Run the app (one terminal):**

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

> `python scripts/dev_db.py` prints the `DATABASE_URL` and then exits; Postgres itself keeps running in the background on port `54320`.
> The background worker starts with the app, so queued searches and saved searches fetch leads automatically. Health check: <http://127.0.0.1:8001/healthz> → `ok`.

Activate the venv with `venv\Scripts\Activate.ps1` before running these commands. Press `Ctrl+C` in the app terminal to stop the app and its worker.

---

## Demo data

For a populated UI (12 leads, 5 jobs, 3 searches, credits, audit entries):

```powershell
python -m scripts.demo_data
```

It is idempotent and only writes to the database configured in `.env` — do not run it in production.

---

## Login details

Open <http://127.0.0.1:8001/auth/login>.

Local demo credentials (change these before any deployment):

| Role | Email | Password |
|---|---|---|
| System owner | `admin@leadforge.local` | `AdminPass123!` |
| Tenant owner | `owner@leadforge.local` | `OwnerPass123!` |
| Team member | `member@leadforge.local` | `TeamPass123!` |

Everyone signs in on the same URL. The system owner lands on `/admin`; tenant owners and team members land on `/dashboard`. There are no demo role-fill buttons — enter real credentials. Override the seeded accounts with `ADMIN_EMAIL` / `ADMIN_PASSWORD`, `LF_DEMO_OWNER_EMAIL` / `LF_DEMO_OWNER_PASSWORD` and `LF_DEMO_MEMBER_EMAIL` / `LF_DEMO_MEMBER_PASSWORD` in `.env` **before** running `scripts.seed`.

The system owner has no customer workspace membership; the demo tenant owner owns `Admin Org` and the demo team member belongs to it. New user signup at `/auth/signup` creates a tenant owner, org, and 7-day Starter trial with 10 credits. Pricing CTA links carry `?plan=` so the selected plan is applied at signup.

---

## Roles & teams

| Platform role | Who | Can do |
|---|---|---|
| `system_owner` | LeadForge operator | Admin panel, plans, CMS, blogs, provider vault, notifications, audit log |
| `tenant_owner` | Purchasing customer | Workspace usage, billing/plan changes, add/remove teammates within plan seats |
| `team_member` | Invited teammate | Workspace usage only; cannot change plan, seats, or admin settings |

The seeded `admin@leadforge.local` account is a **system owner**, separate from the tenant owner created by signup. A tenant owner adds teammates at `/team` with a name, work email and temporary password; they sign in on the same `/auth/login` URL. Removing a member revokes their workspace access. Seat limits come from the active plan row and are enforced server-side.

`POST /billing/subscribe` is guarded by the tenant-owner check, so a team member cannot upgrade or downgrade a plan even by posting the form directly.

---

## CMS, blogs & SEO/GEO

### Site CMS

Open `/admin/cms` to edit every public copy block without touching code:

- brand name, tagline, support email and footer note
- SEO title/description/keywords, social handle and OG image
- GEO answer, summary, category and FAQs
- hero, proof, problem, features, comparison, steps, FAQ and final CTA copy
- blog heading/subheading and footer blurb/links/copyright

Content is stored as JSON in `site_settings`, layered over shipped defaults in `app/services/cms.py`. Every render reads the latest saved values, so a save is reflected on the landing page immediately.

### Blog

- Admin: `/admin/blog` → **New article**, edit, publish/unpublish and delete.
- Body uses a safe Markdown subset (headings, lists, blockquotes, links, inline code, bold); raw HTML is escaped.
- Public: `/blog` and `/blog/{slug}`; only published articles are visible.
- Seeded with three launch articles via `python -m scripts.seed`.

### SEO + GEO

- `base.html` emits canonical, description, keywords, robots, Open Graph and Twitter tags on every page.
- `components/seo.html` emits Schema.org JSON-LD: Organization, WebSite, SoftwareApplication, WebPage, FAQPage and BlogPosting.
- `/robots.txt` disallows private app/admin routes and points to the sitemap and `llms.txt`.
- `/sitemap.xml` lists public pages plus every published article with last-modified dates.
- `/llms.txt` gives AI assistants a concise, citable summary and article index.
- All of these values come from the CMS, so admin edits update structured data too.

---

## Provider vault & notifications

Open `/admin/providers` to manage system credentials:

- Values are Fernet-encrypted with a key derived from `SECRET_KEY`; the browser only ever receives masked previews.
- Hold the eye control to reveal a secret for a few seconds; the reveal is an explicit POST and is written to the audit log without the value.
- **Test** performs a low-cost provider-specific probe and scrubs secrets from the result message.
- Add/edit/delete **custom** providers. For an OpenAI-compatible AI provider, set name, Base URL, model and key, then use **Fetch models** to populate available model ids.
- Public no-key providers: OpenStreetMap/Nominatim, Overpass, Wikidata and GLEIF. OpenStreetMap and Wikidata are also available as no-key lead sources.
- `.env` keys remain as a compatibility fallback, but a disabled vault row wins over `.env`.

Open `/admin/notifications` to configure SMTP and email templates:

- SMTP host/port/user/password/from/STARTTLS are stored in the vault (password encrypted) with a `.env` fallback.
- Event switches: password reset, search completed, search failed and payment receipt.
- Each event has editable subject, plain-text body and HTML body, with a light/dark theme and live preview.
- Default HTML uses `theme_bg`, `theme_fg`, `theme_muted` and `theme_border` tokens, so switching theme restyles the email without editing markup.
- All outbound mail goes through `send_notification`, so template and switch changes take effect immediately.

---

## How it works

1. `POST /searches` creates a `searches` row and a queued `jobs` row.
2. The app's built-in worker claims the job with `SELECT ... FOR UPDATE SKIP LOCKED`.
3. `planner.plan_query` chooses sources and filters (LLM or rule-based).
4. `asyncio.gather` runs all enabled sources in parallel; failures are isolated per source.
5. `merge` deduplicates incoming records; credits are reserved for the target count.
6. `enrich` tries Apollo → Hunter → Skrapp; `score` assigns 0–100, tier, pain point, reason (and opener for Pro).
7. Leads are inserted (org-scoped dedupe), unused credits are refunded, and the job is marked done or failed.
8. Failed jobs retry up to 3 times; stale running jobs are recovered after 15 minutes.

Data flow and design decisions are documented in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [DECISIONS.md](DECISIONS.md).

---

## Routes

| Area | Routes |
|---|---|
| Public | `/`, `/pricing`, `/privacy`, `/terms`, `/blog`, `/blog/{slug}`, `/robots.txt`, `/sitemap.xml`, `/llms.txt` |
| Auth | `/auth/login`, `/auth/signup`, `/auth/forgot`, `/auth/reset`, `POST /auth/logout` |
| User app | `/dashboard`, `/searches`, `POST /searches`, `/jobs/{id}`, `/jobs/{id}/status`, `/leads`, `POST /leads/bulk`, `/leads/export?fmt=csv\|xlsx`, `/team`, `POST /team/add`, `POST /team/{id}/remove` |
| Billing | `/billing/pricing`, `POST /billing/subscribe` (tenant owner only), `/billing/portal`, `POST /billing/webhook` |
| API (Pro) | `POST /api/v1/searches`, `GET /api/v1/leads` |
| Admin | `/admin`, `/admin/users`, `/admin/jobs`, `POST /admin/jobs/clear`, `/admin/plans`, `/admin/providers`, `/admin/notifications`, `/admin/audit`, `/admin/cms`, `/admin/blog`, `/admin/blog/new`, `/admin/blog/{id}/edit` |
| Ops | `/healthz` |

Admin capabilities are described in [docs/ADMIN.md](docs/ADMIN.md).

---

## Configuration

All configuration comes from `.env` (never commit it). Full reference: [.env.example](.env.example).

| Variable | Purpose |
|---|---|
| `APP_NAME`, `APP_ENV`, `SECRET_KEY`, `BASE_URL`, `PORT`, `LOG_LEVEL` | App identity, session signing, URLs, logging |
| `DATABASE_URL`, `DB_POOL_SIZE` | PostgreSQL connection and pool |
| `LLM_PROVIDER`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_STRONG_MODEL`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `LLM_TIMEOUT`, `LLM_MAX_RETRIES` | Legacy AI planning/scoring fallback (`none` = rule-based). Prefer the custom AI provider in the vault |
| `APOLLO_API_KEY`, `HUNTER_API_KEY`, `SKRAPP_API_KEY` | Legacy enrichment fallback; prefer the provider vault |
| `TAVILY_API_KEY`, `SERPER_API_KEY`, `GOOGLE_PLACES_API_KEY` | Legacy search/place fallback; prefer the provider vault |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TLS` | Legacy SMTP fallback; prefer `/admin/notifications`. Omitted = reset links logged to console in dev |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`, `RAZORPAY_MODE` | Billing (test/live) |
| `KEY_MODE` | `platform` (implemented); `byo` is a flagged TODO |
| `WEBHOOK_TIMEOUT` | Webhook delivery timeout |
| `TRIAL_CREDITS`, `TRIAL_DAYS` | Trial defaults (10 credits / 7 days) |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `ADMIN_NAME` | Admin seed |
| `RATE_LIMIT_JOBS_PER_HOUR` | Per-org job creation limit |

Without paid API keys the app still runs: free public-directory sources remain available, and planning/scoring fall back to rules. Add vault credentials to unlock paid sources and enrichment.

---

## Credits & plans

1 credit per lead delivered. Credits are reserved before a job and refunded if unused; insufficient credits block job creation.

| Plan | Price | Credits/mo | Seats | Highlights |
|---|---:|---:|---:|---|
| Starter | ₹999 | 50 | 1 | Multi-source discovery, basic scoring, CSV/XLSX |
| Pro | ₹2,999 | 300 | 5 | Deeper scoring, AI openers, saved searches, API access |

Plans live in the `plans` table and are seeded by `scripts.seed`. The admin panel at `/admin/plans` edits **name, price, credits, seats and capability flags**; the landing page, `/pricing` and `/billing/portal` render directly from those rows, so admin changes appear immediately. Provider/source names are intentionally hidden from plan displays — they are system-vault configuration, not a customer-facing entitlement. Limits are never hardcoded in routes.

---

## Tests

```powershell
python -m pytest -q
```

The suite (17 tests) uses embedded PostgreSQL via `pgserver`; current status: **17 passed**.

---

## Deployment

Docker is optional; the app also runs directly on a VPS or PaaS.

- **Docker (simplest managed stack):** copy `.env.example` to `.env`, set at least `APP_ENV=prod`, a unique `SECRET_KEY`, public HTTPS `BASE_URL`, a URL-safe `POSTGRES_PASSWORD`, Stripe/SMTP values, then run `docker compose --env-file .env up -d --build`. Compose starts Postgres, runs migrations + seed on the web container, serves the app on `${PORT:-8000}`, and runs the queue worker as a separate service. Check readiness with `docker compose --env-file .env exec web python scripts/launch_readiness.py`. See `docs/PRODUCTION_CHECKLIST.md` (easy checklist) and `docs/PRODUCTION_SETUP.md` (details).
- **Render / Railway:** `Procfile` + `render.yaml` define one web service (with the built-in worker) and managed Postgres. Release command: `alembic upgrade head && python -m scripts.seed`. Deploy by pushing to git. See [docs/DEPLOY.md](docs/DEPLOY.md).
- **VPS (Ubuntu):** `scripts/setup_vps.sh` installs Postgres, the venv, dependencies, migrations, seed, a `leadforge-web` systemd unit, Caddy HTTPS, and `pg_dump` backups. Use `scripts/update.sh` and `scripts/rollback.sh` for releases.

Set the production environment variables in the host dashboard or `.env` (especially `APP_ENV=prod`, a strong `SECRET_KEY`, `TRUSTED_PROXY_CIDRS` behind a reverse proxy, and all provider keys). Never commit `.env`.

---

## Project structure

```text
app/
  main.py                 FastAPI app, /healthz, routers, theme tokens
  config.py               pydantic-settings from .env
  db.py                   SQLAlchemy engine/session
  models/                 users, orgs, plans, subscriptions, searches, jobs, leads, audit, …
  auth/                   login, signup, reset, session + CSRF helpers
  routers/                landing, cms (blog/robots/sitemap/llms), dashboard, searches, leads, billing, team, admin, api
  services/               cms, markdown, seo, crypto, provider_vault, provider_tests, notifications, email,
                          planner, llm, sources/, merge, enrich, score, quota, exporter, integrations
  templates/              Jinja2 pages, layouts, and shared component macros
  static/css/theme.css    Design system tokens/components
  worker.py               Postgres job queue + saved-search scheduler (started by the app)
scripts/
  dev_db.py               embedded Postgres on port 54320
  seed.py                 plans + system owner + demo tenant/team + launch blog articles
  demo_data.py            optional local sample data for demos
alembic/                  migrations
tests/                    pytest suite
docs/                     ARCHITECTURE.md, DEPLOY.md, ADMIN.md, design system
```

---

## Notes

- The legacy Selenium/Chrome/Excel-datastore scraper (`lead_scraper.py`, `preflight.py`, `leadforge_single.py`, `scraper.env`) was removed. Excel/CSV is export-only.
- `KEY_MODE=platform` is implemented; org-owned encrypted keys (`byo`) remain a TODO.
- `/admin` is system-owner only; tenant owners and team members never see admin links. Admin actions (CMS, blog, plans, providers, notifications) are written to the audit log.
- The login page has no role-switch demo buttons. The system owner and tenant owner are distinct accounts, even though they share one login URL.
- Provider secrets are never rendered in GET responses, templates, or audit metadata; only an explicit reveal POST returns a plaintext value to the browser.
- `robots.txt` and `sitemap.xml` are generated dynamically; `llms.txt` is the AI-readable companion to the structured data.
- Keep `.env` out of version control and rotate provider keys before production. Vault credentials take priority over `.env`.

---

**Powered by SSP**
