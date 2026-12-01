# Phase 0–6 re-audit addendum — source hiding, confirmations, loader, config-first launch

Date: 2026-12-01

This addendum is the current local-gate record for the follow-up hardening. It supersedes
conflicting rows in `docs/audit/PHASE6_EVIDENCE.md`; historical evidence is retained but not
used to claim the new behavior.

## Scope

| Area | What changed | Evidence |
|---|---|---|
| Lead origin/source hiding | Per-lead origin is removed from member/admin lead lists, search filters/columns/details, job cards, exports, DSAR payloads, CRM payloads, public proof/compare pages, and CMS/provider-facing wording. `apply_lead_filters` no longer accepts a `source` filter; admin route no longer exposes a `source` query parameter. | `app/routers/leads.py`, `app/routers/admin.py`, `app/services/search_utils.py`, `app/services/exporter.py`, `app/services/signals.py`, `app/services/privacy.py`, `app/services/crm.py`, `app/templates/**`, `tests/test_phase6_growth.py`, `tests/test_new_routes.py` |
| Export defense in depth | `FORBIDDEN_EXPORT_KEYS` denies `source`, `source_key`, `source_type`, `source_url`, `query_hash`, `raw`, and source-family/name keys even if an upstream caller supplies them in a lead dict. | `app/services/exporter.py`, `test_exporter_drops_forbidden_keys_even_if_supplied` |
| Destructive/expensive confirmations | Themed `data-lf-confirm` dialogs cover delete/remove/revoke/cancel/disqualify/suspend/disable/publish/unpublish/clear, DSAR close/submit, credit changes,BYO secret deletion, provider/AI/gateway save/delete, blog draft/publish/update, CMS save, plan changes, search re-run, admin search run, team add, and payment/subscription checkout. The checkout auto-redirect that bypassed confirmation was removed. | `app/templates/base.html`, `app/templates/**`, `tests/test_phase6_growth.py`, `tests/test_ui_cms.py` |
| 3D loading UX | Theme-aware realistic logo cube/orbit/progress overlay appears for form submits, link clicks, and HTMX work; polling requests are exempt and `prefers-reduced-motion` is respected. HTMX is vendored locally (with license file) instead of loaded from a third-party CDN. | `app/templates/base.html`, `app/static/css/theme.css`, `app/static/js/htmx.min.js`, `app/static/js/LICENSE-htmx.txt`, `test_favicon_and_base_links_exist` |
| Config-first launch | `scripts/launch_readiness.py` reports PASS/WARN/BLOCK for env, Stripe IDs, migrations/readiness, and worker topology with `--json` and `--skip-db`. `LF_DISABLE_EMBEDDED_WORKER` allows dedicated web/worker processes. `TRUSTED_PROXY_CIDRS` gates `X-Forwarded-For` trust. | `scripts/launch_readiness.py`, `app/config.py`, `app/main.py`, `app/services/rate_limit.py`, `tests/test_security_hardening.py` |
| Simple Docker deployment | Added `Dockerfile`, `docker-compose.yml`, `.dockerignore`: Postgres + web + dedicated worker, healthchecks, migrations + seed on web start, injected `DATABASE_URL`, `LF_DISABLE_EMBEDDED_WORKER=1`, config via `.env`. | `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `docs/PRODUCTION_SETUP.md`, `README.md` |
| Security hardening | Rate limiting only trusts forwarded IPs from configured proxy CIDRs; `/ops/metrics` uses constant-time token comparison; CSP adds `base-uri`, `object-src`, `frame-ancestors`, `form-action`, allow-listed font/style origins, and prod `upgrade-insecure-requests`. | `app/services/rate_limit.py`, `app/main.py`, `tests/test_security_hardening.py`, `tests/test_phase4_privacy.py` |

## Local gate results

| Check | Result |
|---|---|
| `python -m pytest tests/test_phase6_growth.py -q` | **10 passed, 1 warning** (targeted hardening set: 43 passed, 1 warning) |
| `python -m pytest -q` | **139 passed, 1 warning** |
| Coverage (`scripts/audit.ps1`) | **72% app total** |
| `python -m ruff check app tests scripts` | All checks passed |
| `python -m bandit -q -ll -r app -x app/templates` | clean |
| `python -m detect_secrets scan --no-verify --baseline .secrets.baseline` | clean |
| `python -m pip_audit -r requirements.txt` | No known vulnerabilities found |
| `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/audit.ps1` | **AUDIT PASSED** |
| `git diff --check` | no whitespace errors |
| `docker compose --env-file .env.example config --quiet` | valid Compose interpolation/config |
| `python scripts/launch_readiness.py --skip-db --json` | executable; local dev config correctly reports BLOCK for dev-only `SECRET_KEY` and WARN for missing prod config |

Docker image build and a live `docker compose up` smoke test are not part of the local gate and
are not claimed here. An operator must run them in the target environment with real config.

## Contract

- Local gate = code, migrations, tests, scans, and ephemeral/local Postgres. It is not live Stripe,
  SMTP inbox delivery, legal sign-off, commercial-provider staging, or customer validation.
- Phase 7 remains config-ready but externally blocked where dated proof is missing; see
  `docs/audit/VALIDATION_TRACKER.md`. Nothing in this addendum fabricates that proof.
- Production is config-first: set `.env`, run `docker compose up -d --build`, then
  `docker compose exec web python scripts/launch_readiness.py`. No post-launch source edits are
  part of the contract.

## Post-audit hotfix (2026-12-01) — dev DB outage and readiness checker correctness

**Symptom:** After a local uvicorn restart, `GET /` logged repeated
`psycopg2.OperationalError: connection to server at "127.0.0.1", port 54320 failed: Connection refused`,
followed by a `303` redirect with a server-error toast and a second traceback on the redirected request.

**Root cause:** the local `.env` uses dev mode and points `DATABASE_URL` at the embedded dev Postgres
on port `54320` (`scripts/dev_db.py`); that server was stopped. The middleware frames in the traceback
(`csrf_guard`, `security_headers`, `request_context`) were pass-through only. Running containers on
the host belonged to an unrelated project and did not provide LeadForge's DB.

**Resolution:** started the embedded dev DB with `python scripts/dev_db.py`; no `.env` change and no
data loss. Verified `GET /` → `200` on `127.0.0.1:8001` and `GET /healthz` → `200`. Alembic was
already at head (`k4l5m6n7o8p9`), so no migration was applied.

While validating with the DB online, `scripts/launch_readiness.py` produced two false BLOCKs:
`READYZ` called a non-existent `observability.readiness()` (the real gate is `/readyz` in `app/main.py`)
and `DB_CHECKS` read a non-existent `CreditPackage.sku` (the model field is `code`). Fixed both:
`READYZ` now checks `alembic_version` against `settings.ALEMBIC_HEAD` with the same
`READYZ_REQUIRE_MIGRATIONS` override as `/readyz`, and the credit-package check uses `code`.
Added `tests/test_launch_readiness.py` (5 tests) covering head/stale revisions, the override, and the
`code` regression.

**Verification after hotfix:** `python -m pytest -q` → **144 passed, 1 warning**; coverage **72%**;
`powershell -NoProfile -ExecutionPolicy Bypass -File scripts/audit.ps1` → **AUDIT PASSED**;
`python scripts/launch_readiness.py --json` now reports `DB_CONNECT=PASS`, `READYZ=PASS`,
`CREDIT_PACKAGE_STRIPE_IDS=WARN` (real missing Stripe IDs) and only the expected dev-only
`SECRET_KEY=BLOCK`. Docker image build and live `docker compose up` remain unclaimed; the host
`docker compose ps -a` cannot interpolate until `POSTGRES_PASSWORD` is set in `.env`.
