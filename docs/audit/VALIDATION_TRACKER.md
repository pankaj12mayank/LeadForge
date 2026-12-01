# Validation Tracker — Phase 7 (external evidence)

This file tracks real-world launch evidence. **Do not mark items complete without dated proof.**

## Automated / local gates (already passed)

- Phases 0–6: PASS (local automated gate). See `docs/audit/PHASE*_EVIDENCE.md`.
- Re-audit hardening: PASS (local automated gate): 139 tests, 72% app coverage, Ruff/Bandit/detect-secrets/pip-audit clean, `docker compose config` valid. See `docs/audit/REAUDIT_ADDENDUM.md`.
- Local dry-run proxy (Phase 2): 5×500 leads, `p95=18.22s`. Not real-provider staging.
- `python scripts/launch_readiness.py` is a config checker, not proof of external evidence; local dev config correctly returns BLOCK/WARN until real prod values are supplied.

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