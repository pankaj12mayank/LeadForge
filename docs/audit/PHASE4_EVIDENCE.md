# Phase 4 Evidence — Security + Global Compliance

## Scope implemented

Detailed pre-code plan: `docs/audit/PHASE4_IMPLEMENTATION.md`.

| Area | Implementation | Evidence |
|---|---|---|
| Response hardening | CSP, `nosniff`, `X-Frame-Options`, referrer/permission policy, prod HSTS | `app/main.py`, `tests/test_phase4_privacy.py::test_security_headers_and_public_legal_pages` |
| DSAR | access/export/delete/opt-out requests, due date, SLA state, owner-only JSON download | `app/services/privacy.py`, `app/routers/privacy.py`, `tests/test_phase4_privacy.py` |
| Suppression on export | CSV/XLSX exports filter tenant suppression rows and report `X-Suppressed-Leads` | `app/routers/leads.py`, `test_opt_out_suppresses_csv_export` |
| Log PII redaction | email/phone/secret/bearer redaction filter wired into web + worker startup | `app/services/privacy.py`, `app/main.py`, `app/worker.py` |
| Secret rotation | signed tokens accept current key and `SECRET_KEY_PREVIOUS` during rotation | `app/auth/security.py`, `test_secret_rotation_accepts_previous_key` |
| Legal artifacts | DPA, subprocessor list, LIA, DPIA checklist, SCC notes + public pages | `docs/legal/*`, `app/templates/legal_document.html` |
| Region gate | prod EU/UK launch fails without `DPIA_SIGNED` + `DPA_SIGNED` | `app/config.py`, `test_eu_uk_launch_requires_legal_signoff` |
| Non-root deploy | VPS setup creates `leadforge` system user; service no longer runs as root; canonical 25/14 trial | `scripts/setup_vps.sh`, `test_setup_script_is_non_root_and_uses_canonical_trial` |
| Schema | additive migration for org compliance fields + `privacy_requests` | `alembic/versions/k4l5m6n7o8p9_phase4_privacy.py` |

## Gate results

| Check | Result |
|---|---|
| `python -m pytest tests/test_phase4_privacy.py -q` | **8 passed, 1 warning** |
| `python -m pytest -q` | **119 passed, 1 warning** |
| Coverage (app total) | **71%** (`privacy.py` 92%, `config.py` 97%, `security.py` 90%) |
| `python -m ruff check app tests scripts` | All checks passed |
| `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/audit.ps1` | **AUDIT PASSED** |
| Bandit / detect-secrets / pip-audit | clean / clean / no known vulnerabilities |
| Migration scratch round-trip | `upgrade head`, `check`, `downgrade base`, `upgrade head` → OK |
| Local dev DB | upgraded to `k4l5m6n7o8p9` (head) |

## Production no-code-change contract

`docs/PRODUCTION_SETUP.md` lists every production setting and external object. Phase 4 additions are env-driven: `DATA_REGION`, `LAUNCH_REGIONS`, `DPA_SIGNED`, `DPIA_SIGNED`, `SUBPROCESSORS_URL`, `PRIVACY_EMAIL`, `DSAR_SLA_DAYS`, `SECRET_KEY_PREVIOUS`, `SECURITY_HEADERS_ENABLED`, `PII_LOG_REDACTION`.

## Not claimed

No regulator filing, signed DPA/DPIA/SCC, real DSAR volume, live DAST vendor report, or legal advice. EU/UK remains blocked by config until sign-off toggles are set. These are launch evidence blockers, not code defects.

Phase 4 is **PASS (local automated gate)**. Phase 5 may start after this evidence is accepted.
