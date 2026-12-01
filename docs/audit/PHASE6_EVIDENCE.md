# Phase 6 Evidence — Differentiation + Growth

## Scope implemented

Detailed pre-code plan: `docs/audit/PHASE6_IMPLEMENTATION.md`.

> Re-audit note: the source/origin hiding and launch-hardening follow-up is documented in
> `docs/audit/REAUDIT_ADDENDUM.md`. Where this file conflicts with the addendum, the addendum is current.

| Area | Implementation | Evidence |
|---|---|---|
| Capture/verification export columns | `lead_export_rows(..., db, signal_addon)` adds `captured_at` and plan-gated verification signal fields. Origin keys (`source_key/source_type/source_url/query_hash`) are denied even if supplied upstream. | `app/services/search_utils.py`, `app/services/signals.py`, `app/services/exporter.py`, `tests/test_phase6_growth.py` |
| Suppression-safe export | CSV/XLSX export still applies tenant suppression before download; signal columns included in dynamic headers | `app/routers/leads.py`, `test_export_endpoint_applies_signal_addon` |
| Public proof page | `/proof` shows aggregate counters only, computed from DB rows; no customer names/testimonials | `app/routers/landing.py`, `app/templates/proof.html`, `test_public_proof_and_compare_pages_are_aggregate_only` |
| Comparison with proof | `/compare` renders CMS comparison rows plus live aggregate proof counters and explicit capability-comparison label | `app/templates/compare.html` |
| Weekly fresh-lead delivery | `job.completed` webhook payload includes `fresh_leads`, `provenance_count`, `verification_count`, `schedule_cron`, `delivery_targets` | `app/worker.py`, `test_job_completed_payload_contains_phase6_delivery_fields` |
| Signal add-on | Plan feature `signal_addon`; label derived from captured_at recency + verification rows; gated in exports | `scripts/seed.py`, `app/services/signals.py`, `test_export_includes_provenance_and_signal_addon` |
| Agency/BYO tier | Plan flags `agency/byo_keys`; encrypted tenant secrets at `/team/secrets`; provider map merges tenant keys only when `KEY_MODE=byo` and entitled | `app/services/byo.py`, `app/routers/byo.py`, `app/services/provider_vault.py`, `tests/test_phase6_growth.py` |

## Gate results

| Check | Result |
|---|---|
| `python -m pytest tests/test_phase6_growth.py -q` | **9 passed, 1 warning** (historical); re-audit: see addendum |
| `python -m pytest -q` | **136 passed, 1 warning** (historical); re-audit: **139 passed, 1 warning** |
| Coverage (app total) | **72%** (`signals.py` 93%, `byo.py` 80%, `search_utils.py` 90%) |
| `python -m ruff check app tests scripts` | All checks passed |
| `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/audit.ps1` | **AUDIT PASSED** |
| Bandit / detect-secrets / pip-audit | clean / clean / no known vulnerabilities |

## Production no-code-change contract

- Plan features are DB/seed-driven: `signal_addon`, `agency`, `byo_keys`.
- BYO is enabled only by config + entitlement: `KEY_MODE=byo` and plan feature `byo_keys=true`.
- Public proof/comparison pages read live aggregate DB counters; no hardcoded customer claims.
- Webhook/CRM delivery uses existing configured endpoints/adapters.

## Not claimed

No real customer testimonials, no fabricated proof metrics, no live design-partner signatures, no paid conversion claim. The 10 paying design-partner gate is external and tracked in `docs/audit/VALIDATION_TRACKER.md`.

Phase 6 is **PASS (local automated gate)**. Phase 7 remains external validation and cannot be code-completed.