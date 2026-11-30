# Phase 0 Audit Evidence

**Date:** 30 Nov 2026
**Gate:** Phase 0 — Trust + CI + money correctness
**Result:** PASS (local automated gate). No live deployment or real-money claim is made here.

## Commands and results

| Check | Command | Result |
|---|---|---|
| Full suite | `python -m pytest -q` | `73 passed, 1 warning in ~31s` |
| Coverage | `python -m pytest -q --cov=app --cov-report=term-missing` | `73 passed`, app total `63%` |
| Lint / syntax / pyflakes | `python -m ruff check app tests scripts` | `All checks passed!` |
| Security (medium+) | `python -m bandit -q -ll -r app -x app/templates` | exit `0` |
| Secret scan | `python -m detect_secrets scan --no-verify --baseline .secrets.baseline <tracked + untracked project files>` | exit `0` |
| Dependency audit | `python -m pip_audit -r requirements.txt` | `No known vulnerabilities found` |
| Migration round-trip | isolated pgserver: `alembic upgrade head` → `downgrade base` → `upgrade head` | `MIGRATION ROUND-TRIP OK` |
| Web smoke | isolated migrated DB, `LF_DISABLE_EMBEDDED_WORKER=1` | `/healthz`, `/auth/login`, `/`, `/pricing` → `200` |
| Full audit wrapper | `./scripts/audit.ps1` | `AUDIT PASSED`, exit `0` |

The only pytest warning is Starlette's `anyio.abc.BlockingPortal` deprecation; it is external and does not affect assertions.

## Fixes made during audit/fix

- Embedded worker disabled in test/lifespan contexts to stop leaked DB sessions from blocking session teardown.
- Direct `process_job()` calls now take an explicit lease token before execution.
- `admin_test` no longer bypasses billing; tests assert normal reserve/refund accounting.
- Team member removal no longer disables the global user account.
- `refund()` performs a real idempotent ledger debit; replay does not double-debit.
- CSRF Origin/Referer protection and purpose-separated session/reset tokens verified by tests.
- Provider endpoint validation blocks private/local/reserved/unspecified addresses at request time.
- Initial Alembic migration now drops named PostgreSQL ENUMs on downgrade, making upgrade/downgrade/upgrade repeatable.
- `requirements.txt` pins corrected (`tenacity==9.2.1`, `python-dotenv==1.2.2`) after `pip-audit`.
- `scripts/update.sh` and `scripts/rollback.sh` rewritten: no `git reset --hard`, explicit Alembic target, `.pgpass`-based backup, health-gated rollback.
- `.github/workflows/ci.yml` now runs static/security checks and a migration round-trip before tests.
- Generated cache/coverage files are ignored; `.secrets.baseline` covers project files only and uses portable path keys.

## Phase 0 DoD mapping

- Full pytest green — PASS.
- Reset link cannot authenticate as a session — PASS (`tests/test_phase0_guardrails.py`).
- CSRF cross-origin POST blocked — PASS (`tests/test_phase0_guardrails.py`).
- Refund debits once — PASS.
- Duplicate/reserved job debits once — PASS.
- Stale heartbeat job not recovered — PASS.
- Cron `0 9 * * 1` Monday-only behavior — PASS.
- Prod default secret rejected — PASS.
- Demo users not seeded in prod — PASS.

## Known non-code blockers

None for Phase 0 local gate. Live Stripe/SMTP/provider/deploy/legal validation remains intentionally out of scope and is tracked for later phases.

Phase 0 may now be marked complete. Phase 1 must start only after this evidence is reviewed.
