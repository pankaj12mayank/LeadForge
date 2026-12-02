from __future__ import annotations

import logging
import secrets
import threading
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from pathlib import Path
from app.auth.deps import is_system_owner
from app.auth.security import verify_csrf_token
from app.config import settings
from app.db import SessionLocal, database_status, engine
from app.models import *  # noqa: F401,F403
from app.services.cms import get_cms
from app.services.markdown import render_markdown
from app.services.privacy import configure_log_redaction
from app.services import observability
from app.services.seo import json_ld as build_json_ld
from app.responses import hx_toast, redirect_with_toast

def _safe_redirect_target(request: Request) -> str:
    target = request.headers.get("referer") or "/"
    parsed = urlparse(target)
    if parsed.netloc and parsed.netloc != request.url.netloc:
        return "/"
    if parsed.path == request.url.path:
        return "/"
    safe = parsed.path or "/"
    return safe + ("?" + parsed.query if parsed.query else "")


def _csrf_allowed(request: Request) -> bool:
    """Same-origin check plus optional signed double-submit token verification."""
    session = request.cookies.get("session", "")
    token = request.headers.get("x-csrf-token")
    origin = request.headers.get("origin")

    if token:
        # A signed token bound to this session is proof enough on its own —
        # a cross-site attacker cannot read it (SECRET_KEY-signed, page is
        # same-origin only). Only reject it for a mismatched session, and still
        # enforce same-origin when the browser does send an Origin header.
        if not verify_csrf_token(token, session):
            return False
        if origin:
            parsed = urlparse(origin)
            return parsed.netloc == request.url.netloc and parsed.scheme == request.url.scheme
        # No Origin (some browsers/privacy modes strip Referer too): the valid
        # token already carries the CSRF proof, so allow instead of 403-ing
        # legitimate same-origin fetch() calls.
        return True

    if origin:
        parsed = urlparse(origin)
        return parsed.netloc == request.url.netloc and parsed.scheme == request.url.scheme

    referer = request.headers.get("referer")
    if referer:
        parsed = urlparse(referer)
        return parsed.netloc == request.url.netloc

    # No browser origin/referer and no explicit token: reject mutating session requests.
    return False


_APP_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(_APP_DIR / "templates"))

# Register component macros globally so all templates can use them
_env = templates.env
try:
    _macros = _env.get_template("components/macros.html")
    _mod = getattr(_macros, "module", None)
    if _mod is not None:
        for _name in [
            "button", "input", "select", "badge", "stat_card", "table",
            "pagination", "progress", "bar_chart_3d", "line_chart",
            "donut_3d", "modal", "toast", "empty_state"
        ]:
            if hasattr(_mod, _name):
                _fn = getattr(_mod, _name)
                _env.globals[_name] = _fn
        _env.globals["bar_chart"] = getattr(_mod, "bar_chart_3d", None)
        _env.globals["donut_chart"] = getattr(_mod, "donut_3d", None)
except Exception as _err:
    logging.warning("Could not register component macros globally: %s", _err)

_env.globals["hasattr"] = hasattr
_env.globals["getattr"] = getattr
_env.globals["is_system_owner"] = is_system_owner
_env.globals["home_url"] = lambda user: "/admin" if is_system_owner(user) else "/dashboard"


def _cms_content():
    """CMS content for templates; a short-lived session per render keeps edits instant."""
    db = SessionLocal()
    try:
        return get_cms(db)
    finally:
        db.close()


_env.globals["cms"] = _cms_content
_env.globals["markdown"] = render_markdown
_env.globals["json_ld"] = build_json_ld
_env.globals["settings"] = settings

# Design theme tokens (exact values from docs/design/LeadForge Design System.html)
_env.globals["THEME_LIGHT"] = (
    "--bg:#F3F4F6;--surf:#FFFFFF;--surf2:#EBEEF2;--line:#D9DEE5;--fg:#0E1116;"
    "--mut:#4B5563;--acc:#C8431A;--accfg:#FFFFFF;--acc2:#0B7A75;--ok:#157347;"
    "--ring:rgba(200,67,26,.22);--shadow:0 1px 2px rgba(16,24,40,.06),0 10px 28px -10px rgba(16,24,40,.10);"
    "--shadow-h:0 18px 40px -14px rgba(16,24,40,.28);"
)
_env.globals["THEME_DARK"] = (
    "--bg:#0B0D10;--surf:#14181D;--surf2:#1C2128;--line:#2A313A;--fg:#EEF1F5;"
    "--mut:#9AA4B2;--acc:#FF7A45;--accfg:#1A0B04;--acc2:#3DC9C2;--ok:#4ADE80;"
    "--ring:rgba(255,122,69,.28);--shadow:0 1px 2px rgba(0,0,0,.4),0 10px 28px -10px rgba(0,0,0,.5);"
    "--shadow-h:0 18px 44px -14px rgba(0,0,0,.7);"
)


_worker_thread: threading.Thread | None = None
_worker_stop: threading.Event | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the embedded worker with the web app; no separate terminal needed."""
    global _worker_thread, _worker_stop
    logging.basicConfig(level=settings.LOG_LEVEL.upper())
    configure_log_redaction()
    observability.configure_json_logging()
    observability.init_sentry()

    # Tests and dedicated-worker deployments must not run an embedded worker
    # inside the web process: leaked threads hold DB locks and cause deadlocks.
    if settings.LF_DISABLE_EMBEDDED_WORKER:
        try:
            yield
        finally:
            from app.services.http import close_http_client
            await close_http_client()
        return

    db_ok, db_reason = database_status()
    if not db_ok:
        logging.error(
            "Database unreachable (%s); embedded worker disabled. "
            "Point DATABASE_URL at a running Postgres and run `alembic upgrade head`.",
            db_reason,
        )
        try:
            yield
        finally:
            from app.services.http import close_http_client
            await close_http_client()
        return

    from app.worker import run_forever

    _worker_stop = threading.Event()
    _worker_thread = threading.Thread(
        target=run_forever,
        args=(_worker_stop,),
        name="leadforge-worker",
        daemon=True,
    )
    _worker_thread.start()
    try:
        yield
    finally:
        _worker_stop.set()
        if _worker_thread.is_alive():
            _worker_thread.join(timeout=3)
        from app.services.http import close_http_client
        await close_http_client()


def create_app() -> FastAPI:
    app = FastAPI(title=settings.APP_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def csrf_guard(request: Request, call_next):
        path = request.url.path
        exempt = (
            not settings.CSRF_ENFORCE
            or request.method in {"GET", "HEAD", "OPTIONS", "TRACE"}
            or path.startswith("/api/")
            or path.startswith("/billing/webhook")
            or path in {"/healthz", "/readyz"}
            or not request.cookies.get("session")
        )
        if exempt or _csrf_allowed(request):
            return await call_next(request)
        return JSONResponse(
            {"detail": "CSRF verification failed"},
            status_code=403,
            headers={"Cache-Control": "no-store"},
        )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        if settings.SECURITY_HEADERS_ENABLED:
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
            response.headers.setdefault(
                "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
            )
            csp = (
                "default-src 'self'; base-uri 'self'; object-src 'none'; "
                "frame-ancestors 'none'; form-action 'self'; "
                "img-src 'self' data:; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com data:; "
                "script-src 'self' 'unsafe-inline'; connect-src 'self'"
            )
            if settings.is_prod:
                csp += "; upgrade-insecure-requests"
            response.headers.setdefault("Content-Security-Policy", csp)
            if settings.is_prod:
                response.headers.setdefault(
                    "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
                )
        return response

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        """Attach a request ID to every response and structured log line."""
        import uuid

        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        token = observability.request_id_var.set(rid)
        observability.increment("http_requests_total")
        try:
            response = await call_next(request)
        except Exception:
            observability.increment("http_errors_total")
            raise
        finally:
            observability.request_id_var.reset(token)
        response.headers.setdefault("X-Request-ID", rid)
        if response.status_code >= 500:
            observability.increment("http_errors_total")
        return response

    @app.get("/healthz", response_class=PlainTextResponse)
    async def healthz():
        return "ok"

    @app.get("/readyz")
    async def readyz():
        """Liveness + DB + migration gate used by deploy/rollback scripts."""
        db_ok, db_reason = database_status()
        revision: str | None = None
        if db_ok:
            from sqlalchemy import text

            try:
                with engine.connect() as conn:
                    row = conn.execute(text("SELECT version_num FROM alembic_version")).first()
                    revision = row[0] if row else None
            except Exception:  # noqa: BLE001
                db_ok = False
                db_reason = "alembic_version table missing or unreadable"
        migration_ok = (
            not settings.READYZ_REQUIRE_MIGRATIONS
            or revision == settings.ALEMBIC_HEAD
        )
        ok = db_ok and migration_ok
        return JSONResponse(
            {
                "ready": ok,
                "db": db_ok,
                "db_reason": db_reason,
                "revision": revision,
                "expected_revision": settings.ALEMBIC_HEAD,
                "migration_ok": migration_ok,
            },
            status_code=200 if ok else 503,
        )

    @app.get("/ops/metrics")
    async def ops_metrics(request: Request):
        """Counter + DB alert snapshot. Token protected when configured."""
        configured = settings.METRICS_TOKEN
        supplied = request.headers.get("x-metrics-token", "")
        if configured and not secrets.compare_digest(supplied, configured):
            return JSONResponse({"detail": "Forbidden"}, status_code=403)
        db = SessionLocal()
        try:
            alerts = observability.alert_probe(db)
        finally:
            db.close()
        return {
            "counters": observability.snapshot(),
            "alerts": alerts,
        }

    app.mount("/static", StaticFiles(directory=str(_APP_DIR / "static")), name="static")

    from app.auth.router import router as auth_router
    from app.routers import (
        landing, dashboard, searches, leads, billing, admin, api, team, cms as cms_router,
        integrations, privacy as privacy_router, byo as byo_router,
    )

    app.include_router(auth_router)
    app.include_router(landing.router)
    app.include_router(cms_router.router)
    app.include_router(dashboard.router)
    app.include_router(searches.router)
    app.include_router(leads.router)
    app.include_router(billing.router)
    app.include_router(team.router)
    app.include_router(admin.router)
    app.include_router(api.router)
    app.include_router(integrations.router)
    app.include_router(privacy_router.router)
    app.include_router(byo_router.router)

    @app.exception_handler(StarletteHTTPException)
    async def http_exc(request: Request, exc: StarletteHTTPException):
        headers = dict(exc.headers or {})
        # Preserve explicit redirects (login, logout, role routing).
        if exc.status_code in {302, 303, 307, 308} and "location" in {k.lower(): v for k, v in headers.items()}:
            return Response(status_code=exc.status_code, headers=headers)
        if request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=headers)

        message = str(exc.detail)
        titles = {400: "Check your input", 403: "Access denied", 404: "Not found"}
        title = titles.get(exc.status_code, "Request failed")
        if request.headers.get("hx-request"):
            return hx_toast(message, "bad", title, status_code=exc.status_code, **headers)

        return redirect_with_toast(_safe_redirect_target(request), message, "bad", title)

    @app.exception_handler(RequestValidationError)
    async def validation_exc(request: Request, exc: RequestValidationError):
        errors = exc.errors()
        message = "; ".join(
            str(e.get("msg", "Invalid value")) for e in errors[:3]
        ) or "Invalid value"
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": message}, status_code=422)
        if request.headers.get("hx-request"):
            return hx_toast(message, "bad", "Check your input", status_code=422)
        return redirect_with_toast(_safe_redirect_target(request), message, "bad", "Check your input")

    @app.exception_handler(Exception)
    async def global_exc(request: Request, exc: Exception):
        logging.exception("unhandled error: %s", exc)
        message = "Something went wrong. Please try again."
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": message}, status_code=500)
        if request.headers.get("hx-request"):
            return hx_toast(message, "bad", "Server error", status_code=500)
        return redirect_with_toast(_safe_redirect_target(request), message, "bad", "Server error")

    def custom_openapi():
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version="1.0.0",
            description="LeadForge public API. Authenticate with the X-API-Key header.",
            routes=app.routes,
        )
        schema.setdefault("components", {}).setdefault("securitySchemes", {})["ApiKeyAuth"] = {
            "type": "apiKey",
            "in": "header",
            "name": "X-API-Key",
        }
        for path, operations in schema.get("paths", {}).items():
            if not path.startswith("/api/v1/"):
                continue
            for operation in operations.values():
                if isinstance(operation, dict):
                    operation["security"] = [{"ApiKeyAuth": []}]
        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi

    return app


app = create_app()
