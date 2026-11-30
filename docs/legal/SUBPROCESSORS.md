# Subprocessors

Last reviewed: 2026-11-30. This list is a launch template; production must publish the final approved list and set `SUBPROCESSORS_URL`.

| Provider | Purpose | Data | Region |
|---|---|---|---|
| Cloud/DB host (`DATABASE_URL`) | Application hosting + primary database | Workspace and lead data | Configured `DATA_REGION` |
| Stripe | Subscription billing, tax, invoices | Billing contact, payment metadata | Global/EU as configured |
| SMTP provider (`SMTP_HOST`) | Trial/dunning/security email | User email address | Configured |
| LLM provider (`LLM_PROVIDER`) | Optional opener generation | Lead fields sent by tenant/BYO choice | Configured |
| Search/enrichment sources | Lead discovery and verification | Query terms and public business data | Source-dependent |

Customer-configured API keys and webhook endpoints are tenant-directed destinations and are not LeadForge subprocessors.

To object to a subprocessor, contact `PRIVACY_EMAIL`. Do not set `DPA_SIGNED=true` until the final list is approved.
