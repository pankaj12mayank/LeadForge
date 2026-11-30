# Phase 5 Implementation — Production Ops + Automation

**Status:** implementation doc (written before code changes)  
**Authority:** `docs/IMPLEMENTATION_PLAN.md` §9 and §13.  
**Rule:** Phase 5 is done only after code + tests + full audit pass. Actual 7-day calendar soak is reported pending, never faked.

## 1. Goal

Make launch operations config-driven and health-gated: separate web/worker processes, readiness, structured logs, request/job IDs, optional Sentry, metrics/alerts, non-root deployment, backups and restore drill.

## 2. Production must configure (no code change)

| Env | Purpose |
|---|---|
| `LOG_FORMAT` | `json` in prod, `text` locally |
| `SENTRY_DSN` | optional error reporting; SDK initialized only when set |
| `METRICS_TOKEN` | bearer token for `/ops/metrics` |
| `READYZ_REQUIRE_MIGRATIONS` | require DB revision to equal `ALEMBIC_HEAD` |
| `ALEMBIC_HEAD` | expected revision for readiness |
| `LF_DISABLE_EMBEDDED_WORKER` | `1` on web, unset on dedicated worker |
| `ALERT_COST_PER_LEAD_USD` | hard alert threshold, default `0.12` |
| `RESTORE_TEST_DB_URL` | scratch DB used by restore drill |

## 3. Code changes planned

- `app/services/observability.py`: contextvars, JSON formatter, Sentry init, metrics counters, stale-job counter.
- `app/main.py`: request-ID middleware, readiness endpoint, metrics endpoint, JSON logging init.
- `app/worker.py`: job-ID log context and JSON logging init.
- `app/config.py`: new settings.
- `requirements.txt`: `sentry-sdk` so Sentry needs only a DSN in prod.
- `Procfile`, `render.yaml`: dedicated worker process.
- `scripts/setup_vps.sh`: dedicated systemd worker, `.pgpass` backups under non-root user.
- `scripts/update.sh`, `scripts/rollback.sh`: gate on `/readyz`, not just `/healthz`.
- `scripts/restore_drill.sh`: restore latest dump into `RESTORE_TEST_DB_URL` and verify.
- `scripts/alert_check.py`: automated stale-job/webhook/payment/cost alert probe.
- `docs/ops/DEPLOY_STRATEGY.md`, `docs/ops/ALERTS.md`: health-gated canary/rollback runbook.
- `tests/test_phase5_ops.py`: gate coverage.

## 4. Phase 5 DoD / gate

- `pytest -q` and full audit pass.
- `/readyz` reports DB + migration state; `/ops/metrics` token-protected.
- JSON log records include request/job IDs; Sentry init is DSN-gated and fails safe.
- Dedicated worker process defined for Render/VPS; web disables embedded worker.
- Restore drill passes against a scratch DB; update/rollback use readiness gate.
- Alert probe reports stale jobs / failed webhooks / cost breaches.
- Evidence: `docs/audit/PHASE5_EVIDENCE.md`; plan status updated only after pass.

## 5. Explicitly not claimed

No real 7-day soak, live Sentry event, production backup restore, or canary traffic shift is claimed. Automation is configured and locally verified; calendar/live evidence stays a launch blocker.
