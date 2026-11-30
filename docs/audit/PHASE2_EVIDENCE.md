# Phase 2 Audit Evidence — Pipeline Correctness + Quality

**Date:** 30 Nov 2026
**Gate:** Phase 2 — identity, merge-before-charge, bounded concurrency, provenance, verification, suppression, source policy, region routing and cost instrumentation
**Result:** **PASS (local automated gate).** No live staging or real-provider performance claim is made here.

## Commands and results

| Check | Command | Result |
|---|---|---|
| Phase 2 tests | `python -m pytest tests/test_phase2_quality.py -q` | `7 passed in 3.61s` |
| Full suite | `python -m pytest -q` | `96 passed, 1 warning in ~48s` |
| Coverage | `python -m pytest -q --cov=app --cov-report=term-missing` | `96 passed`, app total `68%`; `identity.py` `97%`, `merge.py` `95%`, `planner.py` `98%`, `suppression.py` `89%`, `verification.py` `85%`, `http.py` `100%` |
| Lint / syntax | `python -m ruff check app tests scripts` | `All checks passed!` |
| Security (medium+) | `python -m bandit -q -ll -r app -x app/templates` | exit `0` |
| Secret scan | `python -m detect_secrets scan --no-verify --baseline .secrets.baseline <tracked + untracked project files>` | exit `0` |
| Dependency audit | `python -m pip_audit -r requirements.txt` | `No known vulnerabilities found` |
| Migration round-trip | isolated pgserver: `alembic downgrade base` → `upgrade head` → `downgrade base` → `upgrade head` | `MIGRATION ROUND-TRIP OK` |
| Alembic model drift | isolated pgserver: `alembic upgrade head` → `alembic check` | `No new upgrade operations detected. ALEMBIC MODEL CHECK OK` |
| Full audit wrapper | `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/audit.ps1` | `AUDIT PASSED`, exit `0` |

The only pytest warning is Starlette's external `anyio.abc.BlockingPortal` deprecation; it does not affect assertions.

## 500-lead performance gate — honest local proxy

The plan asks for **500-lead job p95 < 20 min staging**. No staging environment with configured commercial providers exists in this workspace, so that exact staging gate is **not claimed as complete**. Instead, a clearly labeled local dry-run was executed on an isolated scratch PostgreSQL database with stubbed source, enrichment and scoring adapters and 10 ms simulated latency per stage.

| Run | Leads | Wall time |
|---:|---:|---:|
| 1 | 500 | 13.85 s |
| 2 | 500 | 13.94 s |
| 3 | 500 | 15.18 s |
| 4 | 500 | 16.58 s |
| 5 | 500 | 18.22 s |

`p95 = 18.22 s`, `max = 18.22 s`, far below 20 minutes. The run also asserted 500 delivered leads, 500 provenance rows and 2,000 verification rows per job. Real staging p95 with configured API providers remains a live validation item.

## What Phase 2 implemented

- Deterministic identity keys in `app/services/identity.py`: email, LinkedIn, domain+name, then a stable synthetic key for keyless public-directory records. Synthetic keys are persisted on `Lead.identity_key` and included in the unique `(org_id, identity_key)` constraint.
- `merge.merge_incoming` and `merge.merge_against_org` now use the canonical identity key, so keyless leads are deduplicated instead of dropped and existing org leads are removed before charging.
- Worker flow reordered: source discovery → batch dedupe → suppression → org-level dedupe → truncation to target → **exact credit reservation** → enrichment → scoring → verification → persistence. Credits are reserved only for delivered leads; unused reservations are refunded atomically.
- Job timing added: `jobs.started_at`, `finished_at`, `duration_ms` are populated for success, failure and retry paths.
- New models/migration `i2j3k4l5m6n7`: `LeadVerification`, `LeadProvenance`, `SuppressionList`, `CostEvent`, plus identity and timing columns.
- Every delivered lead gets a `LeadProvenance` row with source key/type/URL, field paths, query hash, policy snapshot and raw reference. Persistence fails closed if provenance count does not equal delivered count.
- Local verification checks persist four rows per lead (`email`, `domain`, `linkedin`, `phone`) with status, confidence and raw detail.
- Suppression filtering checks tenant and global opt-out rows before reservation and before delivery.
- Source policy registry in `app/services/sources/registry.py` enforces commercial-use and region policy; custom sources without explicit `commercial_use_ok` are excluded.
- Query normalization and region routing: planner output gains `region`, `normalized_query`, `normalized_locations`, and sources are ranked by region before execution.
- Bounded fan-out via `gather_limited()` for sources, enrichment and scoring with `SOURCE_CONCURRENCY`, `ENRICH_CONCURRENCY` and `LLM_CONCURRENCY` settings.
- A per-job shared `httpx.AsyncClient` is used by all source/enrichment calls and closed at the end of the job's event loop, avoiding cross-loop pooled-connection reuse.
- TTL domain cache via `app/services/domain_cache.py` prevents repeated email-finder calls for the same domain/name/key fingerprint.
- Cost events are recorded for planner AI calls, source searches, email enrichment and scoring AI calls, flushed but not committed independently so they roll back with the job.

## Fixes made during audit/fix

- `cost.record_cost()` now flushes without committing, so rows are visible to the same transaction while remaining atomic with job persistence.
- Direct `process_job()` invocations now explicitly claim a queued job by setting `status='running'` with the lease token.
- HTTP client lifecycle scoped to each job event loop to prevent stale connection reuse across repeated `asyncio.run()` calls.
- Updated legacy tests for synthetic identities and exact post-dedupe reservation: `test_core.py`, `test_phase0_guardrails.py`, `test_ui_roles_blogs.py`.
- Added `tests/test_phase2_quality.py` covering synthetic identity, suppression/org-dedupe-before-reserve, bounded concurrency, cache behavior, source policy filtering, region normalization, planner cost, and provenance/verification persistence.

## Phase 2 DoD mapping

| Gate | Result | Evidence |
|---|---|---|
| Keyless lead drop fix | PASS | `test_synthetic_identity_keeps_keyless_leads`, `test_dedupe_filters_use_synthetic_identity` |
| `merge_against_org` before charging | PASS | `test_suppression_and_org_merge_happen_before_reservation` (credits `20 → 19`, only 1 delivered) |
| 100% delivered leads provenance | PASS | `test_process_job_persists_provenance_and_verification`, `provenance_count == delivered`, local 500-lead dry-run |
| Cost instrumentation active | PASS | planner/enrichment cost tests + `CostEvent` assertions |
| Bounded concurrency + shared client + cache | PASS | `test_bounded_concurrency_and_domain_cache`, per-job client lifecycle |
| Source policy + region routing | PASS | `test_source_registry_filters_and_region_routes`, `test_query_normalization_and_planner_region` |
| Job timing | PASS | `duration_ms` asserted in process-job test and 500-lead dry-run |
| Migration round-trip + no model drift | PASS | isolated pgserver checks above |
| 500-lead p95 < 20 min **staging** | Pending live validation | Local dry-run proxy `p95 = 18.22 s`; real configured-provider staging not run and not claimed |

## Known live blockers (not faked)

- Staging p95 with real configured source/enrichment/AI provider credentials.
- Provider invoice reconciliation against `CostEvent` estimates.
- Real Stripe/SMTP/tax/pilot validation inherited from Phase 1 and still pending.

Phase 2 may now be marked **PASS (local automated gate)**. Phase 3 may start only after this evidence is reviewed and accepted; the staging performance item remains explicitly tracked above.
