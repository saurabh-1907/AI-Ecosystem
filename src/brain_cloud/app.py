"""Brain Cloud: the hosted Enterprise Brain (website, dashboard, API, hosted MCP)."""

from __future__ import annotations

import logging
import os
import re
import secrets
import time
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import logs
from .config import Settings, load_settings
from .models import init_db, make_engine, make_sessionmaker
from .security import FieldCipher
from .routes import account, api, auth, dashboard, mcp, public
from .web import HERE, Redirect, new_csrf, render

API_PREFIXES = ("/api/", "/mcp/")


def _security_headers(settings: Settings) -> dict[str, str]:
    headers = {
        # No inline scripts or styles anywhere; QR codes are data: images.
        "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                                   "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
    }
    if settings.secure:
        headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return headers


REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
access_log = logging.getLogger("brain_cloud.access")
error_log = logging.getLogger("brain_cloud.error")


def create_app(settings: Settings | None = None, create_schema: bool | None = None) -> FastAPI:
    """Build the ASGI app. In production the schema is managed by migrations
    (`brain-cloud migrate`, run automatically by `brain-cloud serve`), so the app
    never creates tables itself unless asked to (tests, local dev)."""
    settings = settings or load_settings()
    logs.configure(settings.log_format)
    app = FastAPI(title=settings.site_name, docs_url=None, redoc_url=None, openapi_url=None if settings.production else "/api/openapi.json")
    engine = make_engine(settings.database_url, settings.db_pool_size, settings.db_max_overflow)
    if create_schema if create_schema is not None else not settings.production:
        init_db(engine)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    app.state.settings = settings
    app.state.engine = engine
    app.state.SessionLocal = make_sessionmaker(engine)
    app.state.mcp_servers = {}  # version id -> hosted MCP server (snapshot cache)
    app.state.cipher = FieldCipher(settings.secret_key, settings.encryption_key)
    if settings.production and os.environ.get("MAINTENANCE", "on") != "off":
        from .maintenance import start_daily

        start_daily(settings, app.state.SessionLocal)
    expected_host = urlparse(settings.base_url).netloc.lower()
    headers = _security_headers(settings)
    max_body = (settings.max_upload_mb + 1) * 1024 * 1024

    @app.middleware("http")
    async def platform_middleware(request: Request, call_next):
        started = time.perf_counter()
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if REQUEST_ID_RE.match(incoming) else secrets.token_hex(8)
        token = logs.request_id.set(rid)
        path = request.url.path
        try:
            # Host header must be ours in production (health checks may come from the platform).
            if settings.production and path not in ("/healthz", "/livez") and request.headers.get("host", "").lower() != expected_host:
                response = JSONResponse({"error": "unknown host"}, status_code=400)
            else:
                length = request.headers.get("content-length")
                if length and length.isdigit() and int(length) > max_body:
                    response = JSONResponse({"error": "request body too large"}, status_code=413)
                else:
                    request.state.csrf = request.cookies.get(settings.csrf_cookie) or new_csrf()
                    response = await call_next(request)
            for k, v in headers.items():
                response.headers.setdefault(k, v)
            if path.startswith(("/app", "/account", "/login", "/signup", "/invite", "/reset-password", "/verify-email", "/admin", "/api", "/mcp")):
                response.headers.setdefault("Cache-Control", "no-store")
            response.headers["X-Request-ID"] = rid
            access_log.info("%s %s %s", request.method, logs.redact_path(path), response.status_code, extra={
                "method": request.method, "path": logs.redact_path(path), "status": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1), "client_ip": request.client.host if request.client else "",
            })
            return response
        finally:
            logs.request_id.reset(token)

    @app.exception_handler(Redirect)
    async def on_redirect(request: Request, exc: Redirect):
        return RedirectResponse(exc.url, status_code=303)

    @app.exception_handler(HTTPException)
    async def on_http_error(request: Request, exc: HTTPException):
        if request.url.path.startswith(API_PREFIXES):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)
        titles = {403: "Not allowed", 404: "Page not found", 429: "Slow down"}
        return render(request, "error.html", {"title": titles.get(exc.status_code, "Something went wrong"), "detail": exc.detail}, status=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def on_validation(request: Request, exc: RequestValidationError):
        if request.url.path.startswith(API_PREFIXES):
            return JSONResponse({"error": "invalid request", "details": exc.errors()}, status_code=422)
        return render(request, "error.html", {"title": "Invalid request", "detail": "Some form fields were missing or invalid."}, status=422)

    @app.exception_handler(Exception)
    async def on_unhandled(request: Request, exc: Exception):
        error_log.exception("unhandled error on %s %s", request.method, logs.redact_path(request.url.path))
        if request.url.path.startswith(API_PREFIXES):
            return JSONResponse({"error": "internal error", "request_id": logs.request_id.get()}, status_code=500)
        if not hasattr(request.state, "csrf"):
            request.state.csrf = new_csrf()
        return render(request, "error.html", {"title": "Something went wrong", "detail": f"Please try again. If it keeps happening, contact support with reference {logs.request_id.get()}."}, status=500)

    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    for r in (public.router, auth.router, account.router, dashboard.router, api.router, mcp.router):
        app.include_router(r)
    return app
