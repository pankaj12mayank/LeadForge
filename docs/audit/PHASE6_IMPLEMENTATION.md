# Phase 6 Implementation — Differentiation + Growth

**Status:** implementation doc (written before code changes)  
**Authority:** `docs/IMPLEMENTATION_PLAN.md` §10.  
**Rule:** Phase 6 is done only after code + tests + full audit pass. The 10 paying
design-partner gate is real-world evidence and is tracked, never manufactured by code.

## 1. Goal

Turn the pipeline's real, auditable outputs into differentiation: provenance-backed
exports, a public proof page, weekly fresh-lead delivery, a signal add-on, and an
agency/BYO tier — all config/plan-driven so launch needs no source edits.

## 2. Scope and implementation

### 2.1 Provenance export columns

- `app/services/signals.py`: batched read of `LeadProvenance` + `LeadVerification`.
- `lead_export_rows(leads, db=None, signal_addon=False)` adds:
  `source_key`, `source_type`, `source_url`, `query_hash`, `captured_at`,
  `verified_fields`, `signal_label`, `signal_age_days`.
- `app/routers/leads.py` passes `db` and the tenant's plan `signal_addon` feature.
- Values are derived from stored rows only; nothing is invented.

### 2.2 Public proof page + comparison with proof

- `GET /proof`: aggregate, non-sensitive counts — delivered leads, provenance
  coverage %, verification coverage %, export formats, source families — from real DB rows.
- `GET /compare`: CMS comparison rows rendered with the same proof counters,
  explicitly labelled as capability comparison (not customer testimonials).
- Templates: `app/templates/proof.html`, `app/templates/compare.html`.
- No fabricated customer names, logos, or testimonials.

### 2.3 Saved search → weekly fresh leads → webhook/CRM

- Weekly preset cron `0 9 * * 1` documented and offered in the saved-search UI.
- `job.completed` webhook payload adds `fresh_leads`, `provenance_count`,
  `verification_count`, `schedule_cron`, `delivery_targets`.
- CRM adapter already exists (`app/services/crm.py`); payload stays provider-neutral.

### 2.4 Signal add-on

- Plan feature flag `signal_addon` in `scripts/seed.py` (Growth/Scale/Enterprise true).
- `signal_label` = `fresh+verified` / `fresh` / `verified` / `unverified`, derived from
  actual `captured_at` recency and verification rows. No external data is faked.
- Export column and proof-page metric are gated by the feature flag.

### 2.5 Agency / BYO tier

- Plan feature flags `agency` and `byo_keys` in `scripts/seed.py`.
- `app/services/byo.py`: encrypted tenant secrets via existing Fernet crypto;
  owner-only `/team/secrets` endpoints (list names, set, delete) in `app/routers/team.py`
  or a dedicated router. Values never rendered.
- `resolve_provider_map(db, org_id=None)` merges tenant secrets when
  `KEY_MODE=byo` and the plan allows `byo_keys`; worker passes `org.id`.
- Agency tier is a plan/seat/credit configuration, not a separate codebase.

## 3. Config / production (no code edits)

`KEY_MODE=platform|byo` already exists. Plan features are DB rows seeded by
`python -m scripts.seed` and editable by admin without deployment. `LF_OVERWRITE_PLANS`
controls whether seed overwrites production edits.

## 4. Phase 6 DoD / gate

- `pytest -q` and full audit pass.
- Tests cover provenance columns, proof/compare pages, weekly payload, signal gating,
  BYO encryption + entitlement + provider merge.
- Evidence: `docs/audit/PHASE6_EVIDENCE.md`; plan status updated only after pass.
- **External gate (not claimable by code):** 10 paying design partners, tracked in
  `docs/audit/VALIDATION_TRACKER.md` and reported under Phase 7.

## 5. Explicitly not claimed

No real customer testimonial, no invented usage metric, no live design-partner
signature, and no paid conversion. Public proof numbers come from the local DB only.
