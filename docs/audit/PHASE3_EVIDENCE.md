# Phase 3 Audit Evidence — API + Integrations

**Date:** 30 Nov 2026
**Gate:** Phase 3 — self-serve API keys, real `POST /api/v1/searches`, OpenAPI contract, `429` + `Retry-After`, outbound webhook events, CRM starter adapters, streaming exports with formula sanitize
**Result:** **PASS (local automated gate).** No live provider, staging, or customer-facing claim is made here.

## Commands and results

| Check | Command | Result |
|---|---|---|
| Phase 3 tests | `python -m pytest tests/test_phase3_api.py -q` | `11 passed, 1 warning in 12.89s` |
| Full suite | `python -m pytest -q` | `107 passed, 1 warning in ~45s` |
| Coverage | `python -m pytest -q --cov=app --cov-report=term-missing` | `107 passed`, app total `70%`; `api_key.py` `97%`, `schemas/api.py` `100%`, `exporter.py` `96%`, `rate_limit.py` `97%`, `webhooks.py` `86%`, `api.py` `85%` |
| Lint / syntax | `python -m ruff check app tests scripts` | `All checks passed!` |
| Security (medium+) | `python -m bandit -q -ll -r app -x app/templates` | exit `0` |
| Secret scan | `python -m detect_secrets scan --no-verify --baseline .secrets.baseline <tracked + untracked project files>` | exit `0` |
| Dependency audit | `python -m pip_audit -r requirements.txt` | `No known vulnerabilities found` |
| Full audit wrapper | `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/audit.ps1` | `AUDIT PASSED`, exit `0` |
| Migration round-trip | scratch pgserver: `alembic upgrade head` → `alembic check` → `alembic downgrade base` → `alembic upgrade head` | `No new upgrade operations detected.` / `MIGRATION ROUND-TRIP OK` / `ALEMBIC MODEL CHECK OK` |

The only pytest warning is Starlette's external `anyio.abc.BlockingPortal` deprecation; it does not affect assertions.
`.secrets.baseline` changed only to record a hashed placeholder keyword in the new test file; no real secret was introduced.

## What Phase 3 implemented

- `ApiKey` lifecycle columns (`prefix`, `created_by`, `rotated_at`, `revoked_at`) plus a unique `key_hash` constraint, added by migration `j3k4l5m6n7o8` from head `i2j3k4l5m6n7`.
- `app/auth/api_key.py`: `require_api_key` derives `org_id` only from the hashed key row, rejects missing/invalid/revoked keys with JSON `401`, enforces the `api_access` plan feature with `403`, and updates `last_used_at`.
- Self-serve session-authenticated, CSRF-protected JSON endpoints under `/team/api-keys` and `/team/webhooks`: list, create (raw key/secret shown once), rotate (old key revoked), revoke, list/create/delete webhook endpoints. Every mutation writes an `AuditLog` row.
- Real `POST /api/v1/searches`: typed `SearchCreateRequest`/`SearchCreatedResponse`, query composition, target clamp `1..500`, shared `jobs:org:{org_id}` rate limit, billing-active and credit-feasibility checks, and creation of `Search` + queued `Job` rows. Credits are still reserved only by the worker after dedupe/suppression.
- `GET /api/v1/leads` is now typed, org-scoped from the key, and limited to 50 rows.
- JSON-aware API error handling for `422` and `500`; explicit `401/402/403/422/429` OpenAPI responses. `custom_openapi` publishes the `ApiKeyAuth` `X-API-Key` security scheme and attaches it to all `/api/v1/*` operations.
- `app/services/rate_limit.py`: `rate_limit_state()` returns `(allowed, retry_after_seconds)` from the oldest event in the window, so `Retry-After` is computed instead of hardcoded. Legacy `check_rate_limit()` is preserved.
- Outbound webhooks: tenant-owned `WebhookEndpoint` with Fernet-encrypted signing secret and SSRF-validated URL; `WebhookDelivery` has a unique `(org_id, endpoint_id, event_id)` constraint, so duplicate enqueues are no-ops. Deliveries are HMAC-SHA256 signed, attempt-capped at 3, and dispatched from the worker poll loop.
- `job.completed` events are enqueued after `_done_job()` commits, so webhook work cannot roll back credit reservation or provenance persistence (Phase 2 flow unchanged).
- `app/services/crm.py`: starter adapters for `webhook`, `generic`, `hubspot`, `salesforce`, `zoho`, `pipedrive`, `leadops` with one normalized payload contract and a structured `CrmResult`.
- `app/services/exporter.py`: centralized `sanitize_value()` now neutralizes leading whitespace/control characters before formula prefixes; `iter_csv()` streams bounded chunks and `iter_xlsx()` uses a write-only workbook then streams bounded chunks. Both tenant and admin export routes use the streaming generators.

## Phase 3 DoD mapping

| Gate / task | Result | Evidence |
|---|---|---|
| Self-serve key create/list/rotate/revoke | PASS | `test_self_serve_api_key_lifecycle` |
| Real `POST /api/v1/searches` | PASS | `test_api_search_creates_real_search_and_job` |
| OpenAPI contract + API key scheme | PASS | `test_openapi_contract_declares_api_key_and_429` |
| `429` + `Retry-After` | PASS | `test_rate_limit_returns_json_429_with_retry_after` |
| JSON `422`/`500` for `/api/*` | PASS | `test_api_validation_error_is_json` |
| Webhook events + replay-safe delivery | PASS | `test_webhook_delivery_is_replay_safe_and_signed` |
| CRM starter adapters | PASS | `test_crm_adapters_dispatch_structured_results` |
| Streaming exports + formula sanitize | PASS | `test_export_streams_and_sanitizes_formulas`, `test_export_route_streams_sanitized_csv` |
| **Key cannot cross org** | PASS | `test_api_key_cannot_cross_org_and_revoked_key_fails` |
| **Revoked key fails** | PASS | `test_api_key_cannot_cross_org_and_revoked_key_fails`, `test_self_serve_api_key_lifecycle` |
| **Webhook replay safe** | PASS | `test_webhook_delivery_is_replay_safe_and_signed` |
| Plan `api_access` gate | PASS | `test_api_access_feature_gates_key` |
| Unsafe webhook URL rejected | PASS | `test_webhook_endpoint_rejects_unsafe_url` |
| Phase 2 regressions | PASS | Full suite `107 passed`; Phase 2 tests unchanged and still green |

## Scope notes (not claimed as done)

- Self-serve key/webhook management is exposed as session-authenticated, CSRF-protected `/team/*` JSON endpoints. A dedicated Jinja settings page was not part of the Phase 3 plan items and is not claimed.
- Only `job.completed` webhook events are emitted in this phase; additional event types can be added through the same `enqueue_event()` contract.
- Live API usage with real Stripe/SMTP/tax credentials, real-provider staging p95, and customer pilot validation remain open launch blockers from earlier phases and are not claimed here.

Phase 3 may now be marked **PASS (local automated gate)**. Phase 4 starts only after this evidence is reviewed and accepted.

## Post-audit hotfix — local dev DB outage and worker log storm

**Reported symptom:** Uvicorn on `127.0.0.1:8001` repeatedly logged a full `psycopg2.OperationalError` traceback from `leadforge.worker` every 3 seconds: connection to `127.0.0.1:54320` refused.

**Root cause:** the local `.env` points at the embedded dev Postgres on port `54320` (`scripts/dev_db.py`). That server was stopped. After restarting it, a second issue appeared: the dev database was still at Alembic revision `a6b7c8d9e0f1`, so Phase 1–3 columns/tables (`jobs.heartbeat_at`, `cost_events`, `webhook_endpoints`, ...) did not exist. A legacy startup patch had already created `payments.plan_id` with a differently named FK, which made `b7c8d9e0f1a2` fail with `DuplicateColumn`.

**Resolution:**
- Started the embedded dev DB with `python scripts/dev_db.py`; no `.env` change and no local data loss.
- Reconciled the legacy `payments_plan_id_fkey` to the Alembic name `fk_payments_plan_id`, created `ix_payments_plan_id`, stamped `b7c8d9e0f1a2`, then ran `alembic upgrade head`. DB is now at `j3k4l5m6n7o8` (head) with all Phase 1–3 schema present.
- Added `database_status()` in `app/db.py` and a startup preflight in `app/main.py`: if the DB is unreachable, one clear ERROR is logged and the embedded worker is not started.
- Updated `worker.poll_once()` to handle `OperationalError` separately: one concise log per 60-second cooldown, no full traceback, plus a single recovery log when the DB returns.
- Added `tests/test_worker_resilience.py` (outage cooldown, recovery log, preflight helper).

**Verification after hotfix:** `python -m pytest -q` → `111 passed, 1 warning`; `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/audit.ps1` → `AUDIT PASSED`; coverage `70%`; real embedded-worker startup check → `health 200 ok`, worker started/stopped with no DB errors. Preflight failure is covered by `test_lifespan_skips_embedded_worker_when_db_unreachable`.

Phases 0–3 remain **PASS (local automated gate)**. Live provider/staging/legal items listed above are still open; the hotfix does not claim them.
