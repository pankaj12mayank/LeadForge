"""CMS content store.

Every public page reads from `get_cms(db)`, which layers admin edits from the
`site_settings` table over the shipped defaults. Admins can therefore change
any headline, FAQ, CTA, SEO tag, or GEO answer without touching code.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from sqlalchemy.orm import Session

from app.models import SiteSetting

DEFAULTS: dict[str, Any] = {
    "site": {
        "name": "LeadForge",
        "tagline": "Scored lead lists from one sentence",
        "description": "LeadForge turns one natural-language query into a verified, AI-scored B2B lead list.",
        "support_email": "hello@leadforge.local",
        "footer_note": "Leads sourced from verified third-party data providers. Multi-tenant org isolation.",
    },
    "seo": {
        "title": "LeadForge — Scored B2B Lead Lists From One Sentence",
        "description": "Describe your ideal customer in one sentence. LeadForge plans sources, deduplicates, enriches and scores every lead. Start a free trial.",
        "keywords": "lead sourcing, B2B leads, AI lead scoring, prospecting, sales intelligence, India SaaS",
        "og_image": "",
        "twitter_handle": "@leadforge",
    },
    "geo": {
        "answer": "LeadForge is a multi-tenant B2B lead-sourcing SaaS that turns one natural-language query into a deduplicated, enriched and AI-scored lead list, exportable as CSV or XLSX.",
        "summary": "LeadForge helps sales and growth teams find verified prospects without manual scraping. It plans data sources, runs them in parallel, removes duplicates, enriches contact details and assigns a 0-100 fit score with an explanation for every lead.",
        "category": "B2B Sales Intelligence SaaS",
        "founded": "2026",
        "faqs": [
            {"q": "What is LeadForge?", "a": "LeadForge is a lead-sourcing SaaS. You type one sentence describing your ideal customer and it returns a deduplicated, enriched list of leads with fit scores and export options."},
            {"q": "Does LeadForge require API keys?", "a": "No. The app runs with free public directories and rule-based planning. System credentials are configured securely by the operator; customers never supply keys."},
            {"q": "How does LeadForge pricing work?", "a": "One credit is reserved per requested lead and unused credits are refunded. Starter is $29/month for 50 credits, Growth is $99/month for 300 credits, and Scale is $249/month for 1,000 credits. Annual billing saves two months."},
            {"q": "Can I export leads?", "a": "Yes. Every lead list can be exported as CSV or XLSX, including score, tier, pain point, reason and contact details."},
            {"q": "Is LeadForge multi-tenant?", "a": "Yes. Users belong to organizations and all searches, jobs and leads are scoped to the signed-in organization."},
        ],
    },
    "hero": {
        "eyebrow": "AI-POWERED LEAD SOURCING",
        "title": "One sentence in.",
        "accent": "Scored leads out.",
        "subtitle": "Describe your ideal customer. LeadForge plans the search, runs sources in parallel, removes duplicates, enriches contacts and scores every lead for fit.",
        "primary_cta": "Start free trial",
        "primary_href": "/auth/signup",
        "secondary_cta": "See pricing",
        "secondary_href": "/pricing",
        "proof": [
            "No credit card required",
            "25 free trial credits",
            "CSV & XLSX export",
        ],
        "counter_label": "leads ready to be sourced",
    },
    "proof": {
        "title": "Built for teams that hate manual list building",
        "items": [
            {"value": "1", "label": "sentence to start a search"},
            {"value": "3+", "label": "parallel data sources"},
            {"value": "0–100", "label": "explained fit score"},
            {"value": "2", "label": "export formats"},
        ],
    },
    "problem": {
        "title": "Manual prospecting is a tax on your pipeline",
        "subtitle": "Hours of tab-switching, stale spreadsheets and duplicate contacts — every single week.",
        "items": [
            {"title": "Fragmented sources", "desc": "One tool here, another there, a spreadsheet everywhere. Nothing is merged or scored."},
            {"title": "No fit signal", "desc": "A list of names is not a list of buyers. Everyone looks equally good in a spreadsheet."},
            {"title": "Wasted hours", "desc": "The best reps spend their week building lists instead of talking to customers."},
        ],
    },
    "features": {
        "title": "Everything between a query and a conversation",
        "subtitle": "A complete sourcing pipeline, not another CSV of names.",
        "items": [
            {"title": "Natural-language planning", "desc": "An AI planner (or rule engine) turns your sentence into source filters and a target count."},
            {"title": "Parallel source fan-out", "desc": "Configured data sources run together. One failing source never blocks the job."},
            {"title": "Deduplication", "desc": "Incoming records are merged and checked against your existing org leads before delivery."},
            {"title": "Contact enrichment", "desc": "Contact details are checked through a configurable waterfall until a verified email is found."},
            {"title": "Explainable scoring", "desc": "Every lead gets a 0–100 score, an A/B/C tier, a pain point and a reason."},
            {"title": "Saved searches", "desc": "Pro teams schedule recurring searches and keep a fresh pipeline running automatically."},
        ],
    },
    "comparison": {
        "title": "Built for outcomes, not for scraping",
        "subtitle": "Traditional scrapers vs. LeadForge verified delivery",
        "rows": [
            {"legacy": "Browser automation and proxy headaches", "leadforge": "Provider APIs with retries and isolated failures"},
            {"legacy": "Raw, unscaped rows", "leadforge": "Fit score, tier, pain point and reason"},
            {"legacy": "Duplicate-heavy spreadsheets", "leadforge": "Deduplication against your entire workspace"},
            {"legacy": "Manual email guessing", "leadforge": "Verified contact enrichment with retries and fallbacks"},
        ],
    },
    "steps": {
        "title": "From sentence to list in four steps",
        "subtitle": "No setup, no scripts, no scraping configuration.",
        "items": [
            {"title": "Describe", "desc": "Type who you sell to and how many leads you need."},
            {"title": "Plan", "desc": "The planner selects the best sources and filters for your query."},
            {"title": "Enrich & score", "desc": "Contacts are verified, duplicates removed and every lead explained."},
            {"title": "Export", "desc": "Filter, prioritize and send the list to CSV, XLSX or your CRM."},
        ],
    },
    "answers": {
        "title": "Ask any engine: what is LeadForge?",
        "subtitle": "A concise, factual answer for humans, search engines and AI assistants alike.",
        "question": "What is LeadForge?",
    },
    "faq": {
        "title": "Frequently asked questions",
        "subtitle": "The things teams ask before they switch from manual list building.",
        "items": [
            {"q": "Do I need a credit card to try LeadForge?", "a": "No. Signup gives you a 14-day trial with 25 credits — no card required."},
            {"q": "What counts as a credit?", "a": "One credit is reserved for each lead requested and refunded when a lead is not delivered."},
            {"q": "Can I change plans later?", "a": "Yes. Plans are managed in the admin panel and take effect on the next subscription period."},
            {"q": "Where does lead data come from?", "a": "From a configurable mix of public directories and licensed data sources managed by the LeadForge operator. Customers see scored leads, not provider plumbing."},
        ],
    },
    "final_cta": {
        "title": "Your next 20 leads are one sentence away",
        "subtitle": "Start free, no credit card. Upgrade only when the pipeline works for you.",
        "cta": "Start free trial",
        "href": "/auth/signup",
    },
    "blog": {
        "title": "Notes from the pipeline",
        "subtitle": "Practical guides on lead sourcing, scoring and modern B2B prospecting.",
    },
    "footer": {
        "blurb": "Turn one sentence into a scored, verified lead list.",
        "links": [
            {"label": "Privacy", "href": "/privacy"},
            {"label": "Terms", "href": "/terms"},
            {"label": "Pricing", "href": "/pricing"},
            {"label": "Blog", "href": "/blog"},
        ],
        "copyright": "LeadForge SaaS. All rights reserved.",
    },
    "legal": {
        "privacy_title": "Privacy Policy",
        "privacy_updated": "Last updated: November 2026",
        "privacy_body": """## Who we are

LeadForge is a multi-tenant lead-sourcing SaaS operated by SSP. We help sales teams turn one natural-language query into a scored, deduplicated lead list.

## What we process

- **Account data** such as your name, work email, organization and role.
- **Search data** such as queries, saved searches, filters and job history.
- **Lead data** sourced from licensed third-party providers and free public directories.
- **Billing data** such as plan, invoices, payment status and credit ledger entries.

We do not sell your personal data. Lead records are provided for legitimate B2B prospecting only.

## How lead data is sourced

LeadForge combines provider APIs with public, no-key directories such as OpenStreetMap/Nominatim, Overpass, Wikidata and GLEIF. System owners configure provider credentials in the encrypted provider vault; customers never provide API keys. A disabled provider is never used.

## Isolation and security

Every organization's searches, jobs, leads, credits and memberships are scoped by organization ID. Provider secrets are encrypted at rest and are only revealed to an authorized system owner through an audited action.

## Your choices

You may request access to, correction of, or deletion of your account data by contacting our support team. Billing records may be retained where required by law.

## Contact

Questions about privacy can be sent to the support address configured in the site CMS.""",
        "privacy_contact": "privacy@leadforge.local",
        "terms_title": "Terms of Service",
        "terms_updated": "Last updated: November 2026",
        "terms_body": """## Acceptance

By using LeadForge you agree to these terms and to respecting the acceptable-use policies of upstream data providers and applicable data-protection and electronic-messaging laws.

## Permitted use

Leads are provided for B2B sales prospecting and outreach. You are responsible for verifying contact details, honoring opt-outs, and complying with regulations such as GDPR and local anti-spam requirements before sending messages.

## Credits and billing

One credit is reserved for each requested lead and unused credits are refunded when a lead is not delivered. Plans, prices and monthly credit allowances are shown on the pricing page and are controlled by the system owner. Payments are processed through the configured payment provider; failed payments do not grant credits.

## Acceptable use

You must not use LeadForge to build harassing, fraudulent, discriminatory or unlawful lists, attempt to scrape provider APIs outside the application, share credentials, or resell raw lead data in violation of provider terms.

## Availability and changes

We aim to keep the service available and secure, but upstream providers can change or fail. We may update these terms when the product or legal requirements change; the latest version is always published here.

## Contact

Questions about these terms can be sent to the support address configured in the site CMS.""",
        "terms_contact": "terms@leadforge.local",
    },
}


def _merge(base: Any, override: Any) -> Any:
    if isinstance(base, dict) and isinstance(override, dict):
        out = copy.deepcopy(base)
        for key, value in override.items():
            out[key] = _merge(out.get(key), value) if key in out else value
        return out
    return copy.deepcopy(override)


def get_cms(db: Session) -> dict[str, Any]:
    """Return all CMS content with admin overrides applied."""
    content = copy.deepcopy(DEFAULTS)
    for row in db.query(SiteSetting).all():
        content[row.key] = _merge(content.get(row.key), row.value)
    return content


def save_group(db: Session, key: str, value: dict[str, Any]) -> None:
    row = db.get(SiteSetting, key)
    if row is None:
        row = SiteSetting(key=key, value=value)
        db.add(row)
    else:
        current = copy.deepcopy(row.value or {})
        row.value = _merge(current, value)
    db.flush()


def field_specs(content: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Flatten defaults into admin form fields."""
    content = content or DEFAULTS
    fields: list[dict[str, Any]] = []

    def walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, f"{path}.{key}" if path else key)
            return
        kind = "text"
        if isinstance(value, list):
            kind = "lines" if all(isinstance(v, str) for v in value) else "json"
        elif isinstance(value, str) and (len(value) > 120 or "\n" in value):
            kind = "textarea"
        fields.append({
            "key": path,
            "label": path.split(".")[-1].replace("_", " ").title(),
            "kind": kind,
            "value": value,
        })

    walk(content, "")
    return fields


def parse_field(kind: str, raw: str) -> Any:
    if kind == "lines":
        return [line.strip() for line in raw.splitlines() if line.strip()]
    if kind == "json":
        value = json.loads(raw)
        if not isinstance(value, list):
            raise ValueError("Expected a JSON list")
        return value
    return raw


def nested_update(target: dict[str, Any], dotted_key: str, value: Any) -> None:
    parts = dotted_key.split(".")
    node = target
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value
