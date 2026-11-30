# Phase 1 Audit Evidence — Global Billing + Free Trial

**Date:** 30 Nov 2026
**Gate:** Phase 1 — global USD pricing, mandatory free trial, Stripe subscriptions, invoices/tax, dunning, credit packs
**Result:** **PASS (local automated gate).** No live Stripe/SMTP/real-money claim is made here.

## Commands and results

| Check | Command | Result |
|---|---|---|
| Phase 1 tests | `python -m pytest tests/test_phase1_billing.py -q` | `16 passed, 1 warning` |
| Full suite | `python -m pytest -q` | `89 passed, 1 warning in ~27s` |
| Coverage | `python -m pytest -q --cov=app --cov-report=term-missing` | `89 passed`, app total `66%`; `billing_state.py` `83%`, `payments.py` `68%`, `notifications.py` `93%` |
| Lint / syntax | `python -m ruff check app tests scripts` | `All checks passed!` |
| Security (medium+) | `python -m bandit -q -ll -r app -x app/templates` | exit `0` |
| Secret scan | `python -m detect_secrets scan --no-verify --baseline .secrets.baseline <tracked + untracked project files>` | exit `0` |
| Dependency audit | `python -m pip_audit -r requirements.txt` | `No known vulnerabilities found` |
| Migration round-trip | isolated pgserver: `alembic upgrade head` → `downgrade base` → `upgrade head` | `MIGRATION ROUND-TRIP OK` |
| Alembic model drift | isolated pgserver: `alembic upgrade head` → `alembic check` | `No new upgrade operations detected. ALEMBIC MODEL CHECK OK` |
| Web smoke | isolated migrated DB + seeded global catalog, `LF_DISABLE_EMBEDDED_WORKER=1` | `/healthz`, `/`, `/pricing`, `/auth/signup`, `/auth/login` → `200`; signup → `303`; `/billing/portal` → `200` with `Free Trial`, `$29`, `Credit packs`; welcome email shows **25 starter credits** |
| Full audit wrapper | `./scripts/audit.ps1` | `AUDIT PASSED`, exit `0` |

The only pytest warning is Starlette's external `anyio.abc.BlockingPortal` deprecation; it does not affect assertions.

## What Phase 1 implemented

- Canonical global catalog in `scripts/seed.py`: Starter `$29`/mo, Growth `$99`/mo, Scale `$249`/mo, Enterprise custom; annual prices `$290/$990/$2490` (2 months free); credit packs `$15/50`, `$49/200`, `$149/750`. Legacy INR fields kept as local mirrors for the existing one-time checkout flow.
- Mandatory 14-day, 25-credit, no-card trial. `app/config.py` now clamps any lower legacy `TRIAL_CREDITS`/`TRIAL_DAYS` value to the launch promise, so a stale deployment env cannot silently ship a weaker trial. The local ignored `.env` was **not** modified.
- Signup creates `TrialEnrollment`, 25 credits, and a `trialing` subscription; optional `TRIAL_ABUSE_ENFORCE` blocks repeated domain/device trials when enabled.
- `app/services/billing_state.py` is the authoritative state machine: idempotent transitions, persisted billing history, trial/cancel/grace expiry enforcement, and entitlement view (`active`, `read_only`, features).
- Stripe subscription checkout (`mode=subscription`, auto tax, configured Price IDs with ad-hoc fallback), Customer Portal session, and credit-pack checkout. Credits are granted only on **paid invoices**, never on Checkout Session creation alone.
- Stripe webhooks: `invoice.paid`, `invoice.payment_failed`, `invoice.payment_action_required`, `customer.subscription.*`, `customer.subscription.trial_will_end`, and refund handling. Event IDs are persisted for replay safety.
- Tax invoice records with tax amount, Stripe tax transaction ID, hosted invoice URL, and PDF link; portal shows tax invoices.
- Dunning/notifications expanded to 17 events: trial start/end warning, payment failed/action required, grace expiry, cancellation, pause, and receipts.
- 7-day payment grace: access continues during grace, then entitlement becomes read-only with a portal banner.
- Refund behavior is split: recurring/subscription payments revoke access and reverse credits; legacy one-time payments only reverse credits and preserve plan state.
- UI/copy updated for USD/annual pricing, 14-day/25-credit trial, read-only portal banner, Stripe portal button, credit packs, invoice links, and admin Stripe Product/Price ID fields. Legacy `/billing/checkout` and INR one-time flows were preserved additively.
- Admin plan editor validates Stripe IDs with a strict `prod_`/`price_` pattern before saving.

## Fixes made during audit/fix

- `tests/test_phase1_billing.py` added with 16 mocked/webhook/state tests covering trial creation, canonical trial config, expiry, grace revocation, cancellation, subscription checkout, invoice paid/failed/action-required, tax fields, dunning emails, trial-will-end dedupe, refund rollback, legacy one-time preservation, credit packs, portal session, and transition history.
- `app/auth/router.py`: signup now falls back to any available plan instead of inserting a subscription with `NULL plan_id`.
- `app/config.py`: canonical trial minimums enforced at settings validation time.
- `app/services/notifications.py`: welcome default copy aligned to 25 credits.
- Alembic `f5a6b7c8d9e0`: removed duplicate unnamed unique constraints so `alembic check` matches the models.
- Alembic `h2i3j4k5l6m7`: aligned unique indexes for `billing_transitions`, `trial_enrollments`, and `invoices` with model definitions.
- Removed unused imports flagged by `ruff` in `auth/router.py`, `billing_state.py`, and `wallet.py`.

## Phase 1 DoD mapping

| Gate | Result | Evidence |
|---|---|---|
| Signup → trial → 25 credits | PASS | `test_signup_creates_14_day_25_credit_trial`, smoke welcome email |
| Trial expiry → read-only | PASS | `test_trial_expiry_persists_and_blocks_new_and_rerun_searches` |
| Subscription checkout → active on paid invoice | PASS | `test_subscription_checkout_uses_stripe_subscription_mode`, `test_invoice_paid_grants_credits_once_and_records_tax` |
| Renewal/idempotent replay | PASS | duplicate `invoice.paid` event does not double-grant credits |
| Failed payment → grace → revoke | PASS | `test_invoice_failed_enters_grace_and_sends_dunning`, `test_grace_expiry_revokes_access_and_shows_read_only_portal` |
| Cancellation → inactive | PASS | `test_cancelled_subscription_is_inactive` |
| Refund reverses credits and subscription state | PASS | `test_refund_revokes_recurring_access_but_not_legacy_one_time` |
| Tax line present in invoice | PASS | `invoice.tax_minor == 900`, `tax_transaction_id` persisted in invoice-paid test |
| Credit packs do not alter subscription | PASS | `test_credit_pack_checkout_does_not_change_subscription` |
| Legacy one-time checkout preserved | PASS | full suite legacy checkout tests + `test_legacy_one_time_refund_does_not_change_plan` |
| Portal self-serve management | PASS (mocked) | `test_billing_portal_session_uses_stripe_customer` |
| Alembic round-trip + no model drift | PASS | isolated pgserver checks above |

## Known live blockers (not faked)

These require credentials/access and remain pending for a later live-validation phase:

- Real Stripe test/live Products, Prices, Tax, Customer Portal, webhook signature verification, and invoice PDF fetch.
- Real Razorpay recurring/UPI AutoPay mandate validation for the optional India adapter.
- SMTP delivery for trial/dunning/cancellation emails.
- Legal/tax sign-off, domain/Render/VPS access, provider API keys, and real pilot data.

Phase 1 may now be marked **PASS (local automated gate)**. Phase 2 must start only after this evidence is reviewed and accepted.
