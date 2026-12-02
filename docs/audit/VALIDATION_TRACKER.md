# Validation Tracker — Phase 7 (external evidence)

This file tracks real-world launch evidence. **Do not mark items complete without dated proof.**

## Automated / local gates (already passed)

- Phases 0–6: PASS (local automated gate). See `docs/audit/PHASE*_EVIDENCE.md`.
- Re-audit hardening: PASS (local automated gate): 139 tests, 72% app coverage, Ruff/Bandit/detect-secrets/pip-audit clean, `docker compose config` valid. See `docs/audit/REAUDIT_ADDENDUM.md`.
- Local dry-run proxy (Phase 2): 5×500 leads, `p95=18.22s`. Not real-provider staging.
- `python scripts/launch_readiness.py` is a config checker, not proof of external evidence; local dev config correctly returns BLOCK/WARN until real prod values are supplied.

## Automated / local gates (current release window — 01 Dec 2026)

- REST API owner key-management UI (`feat: add owner-only REST API key management flow`, commit `a7b7d93`):
  - `python -m pytest tests/test_phase3_api.py -q` → `14 passed, 1 warning in 12.64s`.
  - Member denial on `GET /integrations` now PASSES: unauthenticated override leakage fixed (dependency override removed, `follow_redirects=False`, assert on `303 → /auth/login`), 403/redirect gate re-verified via full targeted file.
  - `python -m ruff check app/routers/integrations.py tests/test_phase3_api.py` → `All checks passed!`.
- Full local gate (`powershell -NoProfile -ExecutionPolicy Bypass -File scripts/audit.ps1`) → `152 passed, 1 warning`, coverage run, Ruff/Bandit/detect-secrets/pip-audit clean, `AUDIT PASSED` (exit 0).

## Automated / local gates (final release window — 02 Dec 2026, after forgot/reset test gap fix)

- Forgot/reset password route-level gap fix (A-to-Z bug hunt, Point 1): added `tests/test_auth_password_reset.py` — `POST /auth/forgot` token creation + redirect, unknown-email anti-enumeration, `POST /auth/reset` valid-token rotation + password verify + single-use, invalid-token rejection.
- Final full gate after fix: `python -m pytest -q` → `156 passed, 1 warning in 31.46s`; coverage run → `TOTAL 72%`; Ruff/Bandit/detect-secrets/pip-audit clean; `AUDIT PASSED` (exit 0).
- Live DB state check (02 Dec 2026): users=1 (super admin only), organizations/leads/api_keys/password_reset_tokens=0, plans=4 (catalog) — no demo/seed data in live DB; demo credentials reserved for local dev.

## Docker / live smoke (01 Dec 2026, local docker compose stack)

- `docker compose --env-file .env up -d --build web worker` → db/web/worker all `Up (healthy)`.
- `docker compose --env-file .env exec -T web alembic upgrade head` → `m6n7o8p9q0r1 (head)`.
- `GET /healthz` → `200`; `GET /readyz` → `200`, `{"ready":true,"db":true,...,"revision":"m6n7o8p9q0r1","expected_revision":"m6n7o8p9q0r1","migration_ok":true}`.
- Live unauthenticated auth-gate check on new page: `GET /integrations` → `303 See Other` → `/auth/login` (login required) — confirms the new route is registered and served by the rebuilt image. Owner/member authenticated rendering and team-member denial are covered by the local automated gate (`tests/test_phase3_api.py`); live authenticated owner verification is pending real admin credentials in the target environment.

## External blockers / evidence required

| Item | Target | Status | Evidence |
|---|---:|---|---|
| Docker build + `docker compose up` smoke in target environment | web/worker/db healthy, migrations + seed run | Pending | command logs + `/healthz`, `/readyz` output |
| Stripe live/test-mode checkout + webhook replay | real account, all subscribed events | Pending | dashboard + webhook logs |
| SMTP delivery | trial/welcome/dunning/reset inbox delivery | Pending | inbox/screenshots/log IDs |
| Stripe Tax / Customer Portal / Dunning | configured in Stripe | Pending | Stripe config screenshot/export |
| Staging p95 with commercial providers | 500 leads < 300s, 0 stale jobs | Pending | staging run logs |
| Provider cost reconciliation | `CostEvent` vs invoices, <= $0.08 avg, alert > $0.12 | Pending | cost report |
| DPA/DPIA/SCC/subprocessors legal sign-off | EU/UK only when signed | Pending | signed docs/version/date |
| Restore drill on production-like backup | pass before launch | Pending | run log |
| 7-day staging soak | no critical defects | Pending | dated log |
| 100 trials | >=25% activation, >=15% paid | Pending | analytics report |
| 200 verified leads | >=70% usable | Pending | QA sample |
| 15 demos / 5 ready-to-pay | sales evidence | Pending | CRM notes |
| 10 paying design partners | Phase 6 business gate | Pending | contracts/invoices |
| Landing signup | >=8% | Pending | analytics |
| Month-1 churn | <5% | Pending | billing report |

## Failure pivot

If Phase 7 validation fails, auto-pivot to Agency/BYO-first or credit-bundle-only as defined in `docs/IMPLEMENTATION_PLAN.md`. No fake pass.