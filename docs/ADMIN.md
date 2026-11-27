# Admin panel

Access: `/admin`, **system owner only**. The seeded account (`admin@leadforge.local` by default) is a system owner with `ADMIN_EMAIL` / `ADMIN_PASSWORD` set before `python -m scripts.seed`. It has no customer workspace membership. Tenant owners and team members log in on the same URL but land on `/dashboard` and never see admin links. For local demos, `python -m scripts.seed` also creates `owner@leadforge.local` (tenant owner) and `member@leadforge.local` (team member) in `Admin Org`.

## Sections

- **Overview** — users, orgs, MRR (active subscriptions), jobs/day, failure rate, API cost/day.
- **Users / Orgs** — search, view, suspend/activate, impersonate (audited), manually grant credits, change plan. The user list shows both the platform role (system owner / tenant owner / team member) and the workspace role (owner / member).
- **Jobs monitor** — list/filter by status, view error, retry, cancel, and **Clear job history** (terminal jobs by default).
- **Plans editor** — edit plan name, price, credits, seats and capability flags. Applies immediately to landing, pricing and the customer billing portal. Source/provider names are not exposed here.
- **Site CMS** — sectioned editor with sidebar, search, structured list/object editors, dirty-state indicator and per-section save bar. Edits landing copy, SEO tags, GEO answers/FAQs, footer and CTA text; reflected on public pages immediately.
- **Blog editor** — create/edit/publish/unpublish/delete Markdown articles; public `/blog` shows only published posts.
- **Provider vault** — see below.
- **Notifications** — see below.
- **Audit log** — actor, action, target, meta and timestamp. Reveals are recorded without the secret value.

## Provider vault

`/admin/providers` replaces the old fake provider-health table and the static OpenAI/Ollama and LeadOps rows.

- Credentials are Fernet-encrypted in `provider_configs.secret_ciphertext`; the encryption key is derived from `SECRET_KEY`.
- Cards show masked values (`sk-••••••••`) and never the ciphertext or plaintext.
- Hold the eye control (hover/focus) to reveal a credential; mouse-out/blur restores the mask. Reveal is an explicit POST, requires a system owner, and is audited.
- **Test** runs a low-cost, provider-specific probe. Result messages are scrubbed of secrets before storage or display.
- **Edit** any provider to update name, kind, category, Base URL, model, enabled flag, public flag and non-secret config JSON. Leaving the key field blank keeps the current secret.
- **Add provider** creates custom providers, including an OpenAI-compatible AI provider. Choose kind `LLM`, set Base URL and model, then **Fetch models** to list available model ids. The worker uses this provider for scoring when configured.
- **Delete** is available for custom providers only; built-in providers can be disabled.
- Seeded no-key public providers: OpenStreetMap/Nominatim, Overpass, Wikidata and GLEIF. OpenStreetMap and Wikidata are wired as free lead sources.
- `.env` keys still work as a compatibility fallback, but a disabled vault row blocks both the stored key and the env fallback.

## Notifications

`/admin/notifications` controls outbound email.

- SMTP host, port, username, password, from address and STARTTLS are saved into the vault; the password is encrypted. A blank password keeps the current one.
- **Test connection** performs a real SMTP login probe through the vault.
- Event switches: password reset, search completed, search failed and payment receipt.
- Each event has editable subject, plain-text body and HTML body, with a light/dark theme selector and live preview.
- Default HTML uses `{{ theme_bg }}`, `{{ theme_fg }}`, `{{ theme_muted }}` and `{{ theme_border }}`, so the theme selector restyles the email without editing markup.
- Common variables: `app_name`, `app_url`, `support_email`, plus event data such as `reset_url`, `query`, `lead_count`, `error`, `amount` and `plan_name`.
- All application mail goes through `send_notification`, so switches and template edits take effect immediately.

## Roles & seats

- `system_owner`: full admin console; separate from customer accounts.
- `tenant_owner`: created by signup; manages billing, plan and `/team` membership.
- `team_member`: added by a tenant owner at `/team`; signs in on the same URL, uses the workspace, and cannot change the plan.
- Seat count comes from the active plan row. Add-member is blocked server-side when `used >= seats`.
- Removing a member deletes only their membership for that org; the user is deactivated if they have no remaining memberships.

## Plans

Plan changes affect new subscription periods; existing subscriptions keep their plan until changed. Monthly credits reset on each successful Razorpay charge.
