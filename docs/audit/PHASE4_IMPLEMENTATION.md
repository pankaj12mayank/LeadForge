# Phase 4 Implementation — Security + Global Compliance

**Status:** implementation doc (written before code changes)  
**Authority:** `docs/IMPLEMENTATION_PLAN.md` §8 and §13.  
**Rule:** Phase 4 is done only after code + tests + full audit pass. Phase 5 starts after that.

## 1. Goal

Make the compliance/security layer configuration-driven so production launch needs **env values and external sign-offs, not code edits**.

In scope:

1. OWASP-aligned response headers and session-cookie hardening.
2. GDPR/UK GDPR/CCPA/CPRA self-serve privacy flows: access, export, delete, opt-out.
3. DSAR SLA tracking (`due_at`, overdue state) with automated tests.
4. Suppression list enforced on CSV/XLSX exports, not only during enrichment.
5. PII redaction in application logs (email, phone, API keys, bearer tokens).
6. Zero-downtime secret rotation via `SECRET_KEY_PREVIOUS`.
7. Legal artifacts: DPA template, subprocessor list, LIA/DPIA/SCC checklists and public legal pages.
8. Region gating: EU/UK launch blocked at startup without `DPIA_SIGNED=true`.
9. Non-root VPS service and canonical trial values in the setup script.

## 2. Production must configure (no code change)

| Env | Purpose |
|---|---|
| `DATA_REGION` | Primary storage region tag, shown in privacy context. |
| `LAUNCH_REGIONS` | Comma-separated active regions. EU/UK requires sign-off. |
| `DPIA_SIGNED` | `true` only after legal DPIA sign-off. |
| `DPA_SIGNED` | `true` only after customer DPA is executed. |
| `SUBPROCESSORS_URL` | Public subprocessor list URL. |
| `PRIVACY_EMAIL` | DSAR/contact address. |
| `DSAR_SLA_DAYS` | Statutory response window; default 30. |
| `SECRET_KEY_PREVIOUS` | Previous high-entropy key during rotation window. |
| `PII_LOG_REDACTION` / `SECURITY_HEADERS_ENABLED` | Feature switches; both default on. |

Live legal sign-off and real customer requests remain external evidence, not fake completions.

## 3. Code changes planned

- `app/config.py`: new settings + prod validators for EU/UK sign-off and secret rotation sanity.
- `app/models/__init__.py`: `Organization.data_region`, `Organization.sale_opt_out`, `PrivacyRequest` model.
- `alembic/versions/k4l5m6n7o8p9_phase4_privacy.py`: additive migration.
- `app/services/privacy.py`: DSAR bundle, SLA state, delete/opt-out helpers, PII redaction, secret-rotation verification.
- `app/routers/privacy.py`: owner-only `/privacy` page + JSON DSAR endpoints; CSRF inherited from global middleware.
- `app/routers/leads.py`: suppress before export.
- `app/auth/security.py`: try current and previous secret keys.
- `app/main.py` / `app/worker.py`: configure log redaction and security headers.
- `app/templates/legal/*.html` + `app/templates/privacy.html`: public/team views.
- `docs/legal/*`: DPA, subprocessor, LIA, DPIA, SCC templates.
- `scripts/setup_vps.sh`: non-root service, canonical trial, new env template.
- `tests/test_phase4_privacy.py`: all gates above.

## 4. Phase 4 DoD / gate

- `python -m pytest -q` green with new Phase 4 tests.
- `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/audit.ps1` → `AUDIT PASSED`.
- Migration `upgrade head` / `check` clean on scratch DB.
- DSAR SLA test pass; export suppression test pass; no-PII log test pass; secrets scan clean.
- EU/UK prod startup without `DPIA_SIGNED=true` must fail.
- Evidence: `docs/audit/PHASE4_EVIDENCE.md`; plan status updated only after pass.

## 5. Explicitly not claimed

No real regulator filing, signed DPA, real DSAR volume, live DAST vendor report, or legal advice. These are external blockers recorded in evidence.
