# Phase 5 Evidence — Production Ops + Automation

## Scope implemented

Detailed pre-code plan: `docs/audit/PHASE5_IMPLEMENTATION.md`.

| Area | Implementation | Evidence |
|---|---|---|
| Request IDs | middleware sets/echoes `X-Request-ID`, binds to log context, increments counters | `app/main.py`, `tests/test_phase5_ops.py::test_request_id_header_and_counters` |
| Readiness | `/readyz` checks DB + `alembic_version` vs `ALEMBIC_HEAD` (503 on mismatch, break-glass override) | `app/main.py`, `test_readyz_requires_matching_migration` |
| Metrics | `/ops/metrics` token-protected, exposes counters + DB alert probe | `app/main.py`, `test_metrics_endpoint_is_token_protected` |
| Structured logs | `LOG_FORMAT=json` formatter includes request/job IDs and org; Sentry DSN-gated, fail-safe | `app/services/observability.py`, `test_json_log_formatter_includes_request_and_job_ids`, `test_sentry_is_dsn_gated` |
| Job context | worker sets `job_id` context and `jobs_processed_total`; dedicated `python -m app.worker` entrypoint | `app/worker.py`, `Procfile` |
| Dedicated processes | Procfile + Render web/worker with `LF_DISABLE_EMBEDDED_WORKER=1`; VPS systemd `leadforge-worker` as non-root | `Procfile`, `render.yaml`, `scripts/setup_vps.sh`, `test_deploy_config_declares_dedicated_worker_and_ready_gate` |
| Backups | daily `pg_dump` as unprivileged user via `PGPASSFILE`; scratch-DB restore drill script | `scripts/setup_vps.sh`, `scripts/restore_drill.sh` |
| Deploy safety | `update.sh` / `rollback.sh` gate on `/readyz`, not just `/healthz` | `scripts/update.sh`, `scripts/rollback.sh` |
| Alerts | `scripts/alert_check.py` + `observability.alert_probe` for stale jobs, webhook/payment failures, cost breaches | `app/services/observability.py`, `tests/test_phase5_ops.py` |
| Runbooks | canary/rollback + alert thresholds documented | `docs/ops/DEPLOY_STRATEGY.md`, `docs/ops/ALERTS.md` |

## Gate results

| Check | Result |
|---|---|
| `python -m pytest tests/test_phase5_ops.py -q` | **8 passed, 1 warning** |
| `python -m pytest -q` | **127 passed, 1 warning** |
| Coverage (app total) | **71%** (`observability.py` 83%, `main.py` 80%, `config.py` 97%) |
| `python -m ruff check app tests scripts` | All checks passed |
| `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/audit.ps1` | **AUDIT PASSED** |
| Bandit / detect-secrets / pip-audit | clean / clean / no known vulnerabilities |
| detect-secrets baseline | refreshed for Phase 4 test fixtures; no real secrets added |

## Production no-code-change contract

New env keys: `LOG_FORMAT`, `SENTRY_DSN`, `SENTRY_TRACES_SAMPLE_RATE`, `METRICS_TOKEN`,
`READYZ_REQUIRE_MIGRATIONS`, `ALEMBIC_HEAD`, `STALE_JOB_MINUTES`,
`ALERT_COST_PER_LEAD_USD`, `RESTORE_TEST_DB_URL`, `LF_DISABLE_EMBEDDED_WORKER`.
Deploy topology (web + dedicated worker) is defined in `Procfile`, `render.yaml`,
and `scripts/setup_vps.sh`. None require editing source after launch.

## Not claimed

No real 7-day soak, live Sentry event, production restore, live pager delivery,
or canary traffic shift. These are calendar/account/live-evidence blockers,
not code defects.

Phase 5 is **PASS (local automated gate)**. Phase 6 may start after this evidence is accepted.
