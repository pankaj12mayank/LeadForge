# Deploy strategy — health-gated, reversible

## Processes

- `web`: `uvicorn app.main:app`, `LF_DISABLE_EMBEDDED_WORKER=1`.
- `worker`: `python -m app.worker` (dedicated systemd service / Render worker).
- Schema owner: Alembic only, via `preDeployCommand` or `scripts/update.sh`.

`Procfile` and `render.yaml` define both processes. VPS setup installs `leadforge-web` and
`leadforge-worker` systemd units running as the unprivileged `leadforge` user.

## Health gates

| Endpoint | Meaning | Used by |
|---|---|---|
| `/healthz` | process is alive | liveness probe |
| `/readyz` | DB reachable **and** `alembic_version` equals `ALEMBIC_HEAD` | deploy/rollback gate |
| `/ops/metrics` | counters + DB alert probe, `X-Metrics-Token` protected | monitoring |

`READYZ_REQUIRE_MIGRATIONS=false` is the break-glass override when a migration is
intentionally pending. It must be set explicitly in config, never in code.

## Deploy sequence

1. `pg_dump` pre-deploy backup + record current revision (automatic in `scripts/update.sh`).
2. `git pull --ff-only`, `pip install -r requirements.txt`, `alembic upgrade head`, `python -m scripts.seed`.
3. Restart web then worker.
4. Poll `/readyz` up to 12 × 5s. If it never passes: `alembic downgrade <previous>`, `pg_restore`, restart, exit non-zero.
5. Roll back explicitly with `scripts/rollback.sh <revision> [backup]` — no `git reset --hard`.

## Canary

Render/VPS do not run automated traffic shifting. Enable a canary by pointing a
small percentage of traffic at the new release only after `/readyz` passes, and
watch `/ops/metrics` for 15 minutes before full rollout. No live canary is claimed
by the local audit.

## Backups

- Daily `pg_dump -Fc` as the `leadforge` OS user via `PGPASSFILE` (`~/.pgpass`), 7-day retention.
- Restore drill: `RESTORE_TEST_DB_URL=... scripts/restore_drill.sh` restores the latest dump into a scratch DB and verifies required tables + revision.
- Production restore is never tested automatically; the drill is the evidence gate.

## Local gate vs production evidence

The automated audit verifies scripts, endpoints, and a scratch-DB restore path.
It does not claim a real production restore, live Sentry event, or a 7-day soak.
Those remain launch blockers recorded in `docs/PRODUCTION_SETUP.md`.
