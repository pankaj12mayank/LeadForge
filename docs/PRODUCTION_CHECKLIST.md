# Production Checklist — easy, config-first

Ye checklist isliye hai taaki aap **code edit kiye bina** LeadForge ko production-ready bana sako. 
Jo cheez app/config se ho sakti hai, wo yahan hai. Jo cheez external proof hai (real payment, SMTP inbox, legal sign-off, real customers), wo clearly “BLOCKER / proof needed” mark hai — usko fake-complete nahi bola jayega.

## 0. Quick start (Docker)

```powershell
copy .env.example .env
# .env edit karein (neeche values dekhein)
docker compose --env-file .env up -d --build
docker compose --env-file .env ps
docker compose --env-file .env exec web python scripts/launch_readiness.py
```

Expected: `db` healthy, `web` healthy, `worker` up. Readiness me Stripe/SMTP/legal blockers tab tak rahenge jab tak aap real values nahi daalte.

## 1. Must-set before going live

`.env` me ye values set karein. **Kabhi `.env` commit mat karein.**

| Key | Kya set karein | Example / rule |
|---|---|---|
| `APP_ENV` | `prod` | prod validation on |
| `SECRET_KEY` | long random secret | 32+ chars, dev default nahi |
| `BASE_URL` | public HTTPS domain | `https://app.yourdomain.com` |
| `POSTGRES_DB` | DB name | `leadforge` |
| `POSTGRES_USER` | DB user | `leadforge` |
| `POSTGRES_PASSWORD` | strong URL-safe password | random, quotes/special URL chars avoid |
| `ADMIN_EMAIL` | owner/admin email | real inbox |
| `ADMIN_PASSWORD` | strong password | weak/default prod me reject |
| `ADMIN_NAME` | admin name | `Admin` |
| `LF_DISABLE_EMBEDDED_WORKER` | `1` | web/worker alag honge |
| `TRUSTED_PROXY_CIDRS` | reverse proxy CIDRs | Cloudflare/LB/proxy CIDR |
| `METRICS_TOKEN` | random token | `/ops/metrics` protect |

## 2. Stripe / billing (paid production)

Dashboard me create karein, phir IDs `.env`/DB rows me daalein:

| Key / place | Value |
|---|---|
| `STRIPE_SECRET_KEY` | `sk_live_...` |
| `STRIPE_PUBLISHABLE_KEY` | `pk_live_...` |
| `STRIPE_WEBHOOK_SECRET` | `whsec_...` |
| `STRIPE_MODE` | `live` jab real payments on ho |
| Stripe webhook URL | `https://<domain>/billing/webhook/stripe` |
| Plan rows (`plans`) | `stripe_product_id`, `stripe_price_monthly_id`, `stripe_price_annual_id` |
| Credit package rows (`credit_packages`) | `stripe_price_id` |
| `SALES_EMAIL` | real sales inbox for Enterprise `Contact sales` CTA |

Published plan order is fixed: `starter` → `growth` → `scale` → `enterprise`. Legacy `pro` is hidden; never create a $0 self-serve Enterprise price.

Webhook events subscribe karein: `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`, `customer.subscription.trial_will_end`, `invoice.paid`, `invoice.payment_succeeded`, `invoice.payment_failed`, `invoice.payment_action_required`.

**External proof needed:** real/test checkout success, webhook replay idempotent, Stripe Tax/Portal/dunning configured.

## 3. Email / SMTP

| Key | Value |
|---|---|
| `SMTP_HOST` | provider host |
| `SMTP_PORT` | usually `587` |
| `SMTP_USER` | SMTP user |
| `SMTP_PASSWORD` | SMTP password/app password |
| `SMTP_FROM` | `no-reply@yourdomain.com` |
| `SMTP_TLS` | `true` |

**External proof needed:** trial welcome, trial-end, dunning, password reset inbox delivery.

## 4. Security / ops

| Key | Recommended |
|---|---|
| `SECURITY_HEADERS_ENABLED` | `true` |
| `PII_LOG_REDACTION` | `true` |
| `CSRF_ENFORCE` | `true` |
| `LOG_FORMAT` | `json` in prod |
| `SENTRY_DSN` | optional but recommended |
| `READYZ_REQUIRE_MIGRATIONS` | `true` |
| `ALEMBIC_HEAD` | current head (`m6n7o8p9q0r1` unless migrations change) |

Check:

```powershell
curl.exe https://<domain>/healthz
curl.exe https://<domain>/readyz
docker compose --env-file .env exec web python scripts/launch_readiness.py
```

## 5. Optional data providers / LLM

Sirf wahi set karein jinke keys/legal use aapke paas hain:

`APOLLO_API_KEY`, `HUNTER_API_KEY`, `SKRAPP_API_KEY`, `TAVILY_API_KEY`, `SERPER_API_KEY`, `GOOGLE_PLACES_API_KEY`, `LLM_PROVIDER`, `OPENAI_API_KEY` etc.

**Rule:** lead origin/source member/admin ko kabhi expose nahi hona chahiye. Ye app already enforce karta hai; provider config ke baad bhi UI/export check karein.

## 6. Compliance / legal

EU/UK launch se pehle:

| Key | Rule |
|---|---|
| `LAUNCH_REGIONS` | `eu`, `uk` tabhi jab sign-off done |
| `DPA_SIGNED` | `true` only after signed DPA |
| `DPIA_SIGNED` | `true` only after signed DPIA |
| `SUBPROCESSORS_URL` | public URL |
| `PRIVACY_EMAIL` | real privacy inbox |

**External proof needed:** DPA/DPIA/SCC/subprocessor counsel sign-off. App startup/signals isko block karte hain; isko bypass mat karein.

## 7. Go-live smoke test

1. `docker compose --env-file .env up -d --build`
2. `docker compose --env-file .env ps` — db/web healthy, worker up.
3. Login admin.
4. Create test search/job.
5. Export CSV/XLSX — confirm no source/origin columns.
6. Run destructive action — confirm popup.
7. Stripe test/live checkout + webhook replay.
8. Password reset + trial email delivery.
9. `/readyz` 200, `/ops/metrics` only with token.

## 8. Known blockers (not code)

Ye code se “complete” claim nahi honge jab tak proof na ho:

- Real Stripe live/test checkout + webhook replay evidence
- SMTP inbox delivery evidence
- Stripe Tax/Customer Portal/dunning setup evidence
- Staging p95 with commercial providers
- Provider cost reconciliation
- DPA/DPIA/SCC/subprocessor legal sign-off
- Restore drill, 7-day soak
- 100 trials / activation / paid conversion / design partner evidence

Status tracker: `docs/audit/VALIDATION_TRACKER.md`. Setup steps: `docs/PRODUCTION_SETUP.md`.