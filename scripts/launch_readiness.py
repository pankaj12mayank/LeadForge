"""Phase 7 launch readiness checker.

Read-only checks. Reports PASS/WARN/BLOCK for config and DB state so external
setup can be completed without code changes. This does NOT prove live Stripe,
SMTP inbox delivery, legal sign-off, or customer validation.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _status(ok: bool, warn: bool = False) -> str:
    if ok:
        return "PASS"
    return "WARN" if warn else "BLOCK"


def check_env() -> list[dict]:
    from app.config import settings

    checks = []
    is_prod = settings.APP_ENV == "prod"
    checks.append({
        "id": "APP_ENV",
        "status": _status(settings.APP_ENV in {"dev", "prod"}),
        "detail": settings.APP_ENV,
        "action": "Set APP_ENV=prod for production.",
    })
    checks.append({
        "id": "SECRET_KEY",
        "status": _status(len(settings.SECRET_KEY) >= 32 and settings.SECRET_KEY not in {"change-me-in-prod", "dev-secret-key-change-in-prod-please-32chars"}),
        "detail": f"length={len(settings.SECRET_KEY)}",
        "action": "Set unique high-entropy SECRET_KEY (>=32 chars).",
    })
    checks.append({
        "id": "BASE_URL",
        "status": _status(settings.BASE_URL.startswith("https://"), warn=not is_prod),
        "detail": settings.BASE_URL,
        "action": "Set public HTTPS BASE_URL.",
    })
    db = urlparse(settings.DATABASE_URL)
    local_db = db.hostname in {"127.0.0.1", "localhost", "::1"}
    checks.append({
        "id": "DATABASE_URL",
        "status": _status(not (is_prod and local_db), warn=local_db),
        "detail": f"{db.scheme}://{db.hostname}:{db.port or ''}/{(db.path or '').lstrip('/')}",
        "action": "Use managed non-local Postgres in production.",
    })
    checks.append({
        "id": "WORKER_TOPOLOGY",
        "status": _status(settings.LF_DISABLE_EMBEDDED_WORKER if is_prod else True, warn=not settings.LF_DISABLE_EMBEDDED_WORKER),
        "detail": f"LF_DISABLE_EMBEDDED_WORKER={int(settings.LF_DISABLE_EMBEDDED_WORKER)}",
        "action": "Run dedicated web+worker processes; set LF_DISABLE_EMBEDDED_WORKER=1 in prod.",
    })
    checks.append({
        "id": "TRUSTED_PROXY_CIDRS",
        "status": _status(bool(settings.TRUSTED_PROXY_CIDRS.strip()), warn=not is_prod),
        "detail": settings.TRUSTED_PROXY_CIDRS or "missing",
        "action": "Set comma-separated proxy CIDRs/IPs when X-Forwarded-For is used for rate limiting.",
    })
    checks.append({
        "id": "METRICS_TOKEN",
        "status": _status(bool((settings.METRICS_TOKEN or "").strip()), warn=not is_prod),
        "detail": "set" if settings.METRICS_TOKEN else "missing",
        "action": "Set a high-entropy METRICS_TOKEN before exposing /ops/metrics.",
    })
    for name, value, action in [
        ("STRIPE_SECRET_KEY", settings.STRIPE_SECRET_KEY, "Set live Stripe secret key."),
        ("STRIPE_PUBLISHABLE_KEY", settings.STRIPE_PUBLISHABLE_KEY, "Set live Stripe publishable key."),
        ("STRIPE_WEBHOOK_SECRET", settings.STRIPE_WEBHOOK_SECRET, "Set Stripe webhook signing secret."),
        ("SMTP_HOST", settings.SMTP_HOST, "Set SMTP host for trial/dunning/reset emails."),
        ("SMTP_USER", settings.SMTP_USER, "Set SMTP user."),
        ("SMTP_PASSWORD", settings.SMTP_PASSWORD, "Set SMTP password."),
        ("SMTP_FROM", settings.SMTP_FROM, "Set SMTP from address."),
    ]:
        present = bool((value or "").strip())
        checks.append({
            "id": name,
            "status": _status(present, warn=not is_prod),
            "detail": "set" if present else "missing",
            "action": action,
        })
    checks.append({
        "id": "STRIPE_MODE",
        "status": _status(settings.STRIPE_MODE == "live", warn=settings.STRIPE_MODE != "live"),
        "detail": settings.STRIPE_MODE,
        "action": "Set STRIPE_MODE=live before taking real payments.",
    })
    regions = {p.strip().lower() for p in settings.LAUNCH_REGIONS.split(",") if p.strip()}
    restricted = bool(regions & {"eu", "uk", "eu-uk", "europe", "gb"})
    checks.append({
        "id": "LEGAL_SIGNOFF",
        "status": _status(not (restricted and (not settings.DPA_SIGNED or not settings.DPIA_SIGNED)), warn=not restricted),
        "detail": f"regions={sorted(regions)} dpa={settings.DPA_SIGNED} dpia={settings.DPIA_SIGNED}",
        "action": "EU/UK only after DPA/DPIA/SCC counsel sign-off; set signed flags true.",
    })
    checks.append({
        "id": "SENTRY_DSN",
        "status": _status(bool(settings.SENTRY_DSN), warn=True),
        "detail": "set" if settings.SENTRY_DSN else "optional/missing",
        "action": "Set SENTRY_DSN for production error visibility.",
    })
    return checks


def check_db() -> list[dict]:
    checks = []
    try:
        from app.db import SessionLocal
        from app.models import CreditPackage, Plan
    except Exception as exc:  # noqa: BLE001
        return [{"id": "DB_IMPORT", "status": "BLOCK", "detail": str(exc), "action": "Fix app import/DB config."}]

    try:
        db = SessionLocal()
    except Exception as exc:  # noqa: BLE001
        return [{"id": "DB_CONNECT", "status": "BLOCK", "detail": str(exc), "action": "Verify DATABASE_URL and Postgres reachability."}]

    try:
        db.execute(text("SELECT 1"))
        checks.append({"id": "DB_CONNECT", "status": "PASS", "detail": "ok", "action": "None."})
        try:
            from app.config import settings

            row = db.execute(text("SELECT version_num FROM alembic_version")).first()
            revision = row[0] if row else None
            migration_ok = (
                not settings.READYZ_REQUIRE_MIGRATIONS
                or revision == settings.ALEMBIC_HEAD
            )
            checks.append({
                "id": "READYZ",
                "status": _status(migration_ok),
                "detail": json.dumps({
                    "revision": revision,
                    "expected_revision": settings.ALEMBIC_HEAD,
                    "migration_ok": migration_ok,
                }, default=str),
                "action": "Run `alembic upgrade head` so the DB matches ALEMBIC_HEAD.",
            })
        except Exception as exc:  # noqa: BLE001
            checks.append({"id": "READYZ", "status": "BLOCK", "detail": str(exc), "action": "Inspect alembic_version table/migrations."})

        plans = db.query(Plan).all()
        missing_plan_prices = [p.code for p in plans if p.price_usd_monthly and (not p.stripe_price_monthly_id or not p.stripe_product_id)]
        checks.append({
            "id": "PLAN_STRIPE_IDS",
            "status": _status(not missing_plan_prices, warn=True),
            "detail": "ok" if not missing_plan_prices else f"missing={missing_plan_prices}",
            "action": "Set stripe_product_id/stripe_price_monthly_id/stripe_price_annual_id on paid plan rows.",
        })
        packs = db.query(CreditPackage).all()
        missing_pack = [p.code for p in packs if not p.stripe_price_id]
        checks.append({
            "id": "CREDIT_PACKAGE_STRIPE_IDS",
            "status": _status(not missing_pack, warn=True),
            "detail": "ok" if not missing_pack else f"missing={missing_pack}",
            "action": "Set stripe_price_id on credit_packages rows.",
        })
    except Exception as exc:  # noqa: BLE001
        checks.append({"id": "DB_CHECKS", "status": "BLOCK", "detail": str(exc), "action": "Verify schema/migrations and DB permissions."})
    finally:
        db.close()
    return checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    parser.add_argument("--skip-db", action="store_true", help="Skip DB checks")
    args = parser.parse_args()

    report = {"checks": [], "summary": {}}
    report["checks"].extend(check_env())
    if not args.skip_db:
        report["checks"].extend(check_db())
    counts = {"PASS": 0, "WARN": 0, "BLOCK": 0}
    for c in report["checks"]:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    report["summary"] = counts
    report["summary"]["ready_for_external_phase7"] = counts["BLOCK"] == 0

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        for c in report["checks"]:
            print(f"[{c['status']}] {c['id']}: {c['detail']}")
            if c["status"] != "PASS":
                print(f"  action: {c['action']}")
        print("---")
        print(json.dumps(report["summary"]))
        if counts["BLOCK"] == 0:
            print("Config/DB checks have no blockers. External Phase 7 evidence is still required.")
        else:
            print("Blockers present. Fix config/DB before Phase 7 validation.")
    return 0 if counts["BLOCK"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
