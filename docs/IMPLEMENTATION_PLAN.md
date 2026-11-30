# LeadForge Global Launch — Implementation Plan (A–Z)

**Created:** 30 Nov 2026
**Scope:** Global launch, free trial, 90%+ automated audit, phase-gated implementation.
**Rule:** Phase N ko “done” tabhi maana jayega jab uska automated audit pass ho. Next phase sirf uske baad.

---

## 0. Working-tree note

Implementation shuru karne se pehle working tree dirty hai:

- Modified: `app/routers/admin.py`, `app/routers/leads.py`, `app/routers/searches.py`, multiple templates, `tests/test_ui_roles_blogs.py`, `app/worker.py`
- Untracked: `app/services/search_utils.py`, `app/templates/admin/job_detail.html`, `app/templates/admin/job_status_card.html`, `app/templates/admin/lead_search.html`

Ye user work hai. Is plan me inko overwrite nahi kiya jayega. Naye changes targeted edits aur naye files ke through kiye jayenge. `app/worker.py` me maujooda `admin_test` billing bypass ko **neutralized** kiya jayega (key summary me reh sakti hai, par uska koi billing/feature effect nahi hoga) kyunki ye P0 security/money correctness violation hai.

---

## 1. Confidence contract

| Area | Confidence |
|---|---:|
| Code audit / critical findings | 98% |
| Technical feasibility | 96% |
| Competitor/pricing mechanics | 95% official sources |
| Plan with guardrails + kill-switch | 95% |
| Revenue outcome pre-pilot | 75%; pilots ke baad 95% evidence-based |

Revenue ko 95% bolna tabhi valid hoga jab 14–21 din me real cost/conversion data aaye. Isliye validation gate plan ka mandatory hissa hai.

---

## 2. Target product

> **One sentence → delivered, verified, sourced B2B lead list; global coverage, transparent proof, automated refresh; pay only for usable leads.**

### Free trial
- 14 days, no card.
- 25 verified leads.
- 1 seat, CSV/XLSX, provenance, 1 saved search, 3 AI opener demo.
- Abuse controls: email verification, one trial per org/domain/device, job rate limit.

### Paid tiers (USD canonical)
| Tier | Price | Entitlement |
|---|---:|---|
| Starter | $29/mo | 100 verified leads, 1 seat |
| Growth | $99/mo | 500 leads, 5 seats, AI opener, API, saved searches, webhooks |
| Scale | $249/mo | 1,500 leads, 15 seats, BYO keys, white-label |
| Enterprise | Custom | SSO, DPA, SOC2 pack, SLA |
| Top-ups | $15/50, $49/200, $149/750 | Never expire |

India INR mirror optional: Razorpay + UPI AutoPay. Global primary: Stripe Subscriptions + Stripe Tax.

---

## 3. Phase gates

Har phase ka gate:

1. Code change complete.
2. New automated tests added.
3. Full `pytest -q` pass.
4. Phase-specific audit script pass.
5. Evidence saved in `docs/audit/` (generated locally; temp reports gitignore).
6. Sirf uske baad next phase.

Agar gate fail ho: fix → re-audit → pass → next.

---

## 4. Phase 0 — Trust + CI + money correctness

**Timebox:** Day 1 morning → Day 1 evening.

### Scope
| ID | Task |
|---|---|
| P0-01 | Alag password-reset serializer + purpose claim + single-use DB token + expiry |
| P0-02 | Session version (`session_version`) so reset revokes old sessions |
| P0-03 | Prod `SECRET_KEY` / insecure defaults reject |
| P0-04 | CSRF middleware on mutating session requests; Origin/Referer same-origin; token verify if supplied |
| P0-05 | Auth + job rate limits (DB-backed sliding window) |
| P0-06 | Safe redirect helper; all raw `Referer` redirects replaced |
| P0-07 | Provider URL validation at save + request/test time (SSRF) |
| P0-08 | Cross-tenant team add/remove se global `is_active` mutation hatao |
| P0-09 | Refund real debit with idempotency; ledger SUM query; reservation exactly once per job |
| P0-10 | Worker lease token + heartbeat + ownership check; stale recovery heartbeat-aware |
| P0-11 | NULL-safe dedupe + conflict-safe inserts + commit failure refund |
| P0-12 | Cron 5-field matcher; subscription status/expiry gating; `admin_test` bypass neutralize |
| P0-13 | CI `APP_ENV=dev`; demo seed prod gate; plan overwrite gate; startup DDL remove |
| P0-14 | Alembic migration for new tables/columns |

### Phase 0 DoD
- `python -m pytest -q` green.
- Reset link session token nahi chalata; session cookie reset nahi kar sakta.
- CSRF cross-origin POST with session cookie → 403.
- Refund ke baad balance kam; replay par double debit nahi.
- Duplicate/reserved job par sirf ek ledger debit.
- Stale job heartbeat ke saath recover nahi hota.
- `0 9 * * 1` sirf Monday 9 baje chaleta hai.
- Prod default secret start par fail.
- Demo users prod seed nahi hote.

---

## 5. Phase 1 — Global billing + free trial

**Timebox:** Day 1 night → Day 2 morning.

### Scope
- Stripe Products/Prices: Starter, Growth, Scale, Annual, top-ups.
- Stripe Checkout subscriptions + Customer Portal.
- 14-day no-card free trial; `trialing`, `trial_will_end`, `paused/canceled`, `invoice.paid`, `invoice.payment_failed`.
- Trial expiry enforcement in entitlement layer.
- Credit-pack checkout.
- Stripe Tax + tax transaction ID + invoice PDF/download.
- Dunning sequence and emails.
- Razorpay optional India adapter (UPI AutoPay).
- Billing state machine.

### Gate
- Signup → trial → 25 credits → expiry → read-only → checkout → active → renewal → cancel end-to-end test.
- Failed payment revokes Pro after grace.
- Refund reverses credits and subscription state.
- Tax line present in invoice.

---

## 6. Phase 2 — Pipeline correctness + quality

**Timebox:** Day 2 morning.

- Keyless lead drop fix; synthetic identity key.
- `merge_against_org` before charging.
- Bounded concurrency, shared HTTP client, domain cache.
- `LeadVerification`, `LeadProvenance`, `SuppressionList`.
- Source registry with commercial-use/PII/region/retention policy.
- Region-aware source routing and query normalization.

### Gate
- 500-lead job p95 < 20 min staging.
- 100% delivered leads provenance.
- Cost instrumentation active.

---

## 7. Phase 3 — API + integrations

**Timebox:** Day 2 afternoon.

- Self-serve API key create/rotate/revoke.
- Real `POST /api/v1/searches`.
- OpenAPI contract tests.
- 429 + `Retry-After`.
- Webhook events.
- CRM starter adapters.
- Streaming exports + formula sanitize.

### Gate
- Key cannot cross org.
- Revoked key fails.
- Webhook replay safe.

---

## 8. Phase 4 — Security + global compliance

**Timebox:** Day 2 afternoon.

- OWASP ASVS checks, DAST staging.
- GDPR/UK GDPR/CCPA/CPRA flows.
- LIA template, DSAR access/export/delete/opt-out.
- Suppression list applied to exports.
- DPA, subprocessor list, SCC where needed.
- Data residency tag.
- Non-root service, secrets rotation.

### Gate
- DSAR SLA test pass.
- No PII in logs.
- Secrets scan clean.
- EU/UK launch blocked till DPIA sign-off.

---

## 9. Phase 5 — Production ops + automation

**Timebox:** Day 2 evening.

- Separate web + worker processes.
- `/readyz`, JSON logs, request/job IDs.
- Sentry init.
- Metrics + alerts.
- Non-root VPS, blue-green/canary.
- Backup `.pgpass`, restore drill, health-gated rollback.

### Gate
- 7-day staging soak (automation configured; actual soak needs calendar time — report as pending, not fake complete).
- 0 stale jobs.
- Restore drill pass.

---

## 10. Phase 6 — Differentiation + growth

**Timebox:** Day 2 evening.

- Provenance export columns.
- Public proof page.
- Saved search → weekly fresh leads → webhook/CRM.
- Signal add-on.
- Agency/BYO tier.
- Comparison pages with proof.

### Gate
- 10 paying design partners (real-world; cannot be manufactured by code — tracked via validation gate).

---

## 11. Phase 7 — Validation gate

| Test | Pass |
|---|---:|
| 100 trials | >=25% activation, >=15% paid |
| 200 verified leads | >=70% usable |
| Cost | <=$0.08 avg, hard alert >$0.12 |
| Demos | >=5/15 ready to pay |
| Landing | >=8% signup |
| Churn | <5% month-1 |

Fail → auto-pivot Agency/BYO-first ya credit-bundle-only.

---

## 12. Automated audit commands

```powershell
# Local phase gate (includes pytest, coverage, ruff, bandit, detect-secrets, pip-audit)
./scripts/audit.ps1

# Migration round-trip is run against an isolated scratch DB, never the dev DB:
alembic upgrade head
alembic downgrade base
alembic upgrade head
python -m scripts.seed
```

Evidence is written to `docs/audit/`. CI mirrors these checks on an ephemeral PostgreSQL service.

### Current status

| Phase | Status | Evidence |
|---|---|---|
| 0 — Trust + CI + money correctness | **PASS** (local automated gate) | `docs/audit/PHASE0_EVIDENCE.md` |
| 1 — Global billing + free trial | **PASS** (local automated gate) | `docs/audit/PHASE1_EVIDENCE.md` |
| 2 — Pipeline correctness + quality | **PASS** (local automated gate) | `docs/audit/PHASE2_EVIDENCE.md` |
| 3 — API + integrations | **PASS** (local automated gate) | `docs/audit/PHASE3_EVIDENCE.md` |
| 4 — Security + global compliance | **PASS** (local automated gate) | `docs/audit/PHASE4_EVIDENCE.md` |
| 5 — Production ops + automation | **PASS** (local automated gate) | `docs/audit/PHASE5_EVIDENCE.md` |
| 6 — Differentiation + growth | **PASS** (local automated gate) | `docs/audit/PHASE6_EVIDENCE.md` |
| 7 — Validation gate | **BLOCKED (external evidence)** | `docs/audit/VALIDATION_TRACKER.md` |
Phase 4 starts only after Phase 3 evidence is reviewed and accepted. Live Stripe/SMTP/tax/pilot validation, real-provider staging p95, and real customer API traffic remain tracked as later blockers and are not claimed here.

---

## 13. “100% done” definition

A phase is 100% done only when:

- All tasks in that phase implemented.
- All phase tests added and passing.
- Full suite passing.
- Audit evidence reviewed.
- Known failures are fixed, not waived.
- Next phase starts only after that.

No fake completion. If an external dependency is missing (live Stripe keys, DNS, legal sign-off, real customers), it is reported as a blocker, not silently marked done.
