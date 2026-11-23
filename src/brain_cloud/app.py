"""Brain Cloud: the hosted Enterprise Brain (website, dashboard, API, hosted MCP)."""

from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings, load_settings
from .models import init_db, make_engine, make_sessionmaker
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
    }
    if settings.secure:
        headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return headers


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = FastAPI(title=settings.site_name, docs_url=None, redoc_url=None, openapi_url=None if settings.production else "/api/openapi.json")
    engine = make_engine(settings.database_url)
    init_db(engine)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    app.state.settings = settings
    app.state.engine = engine
    app.state.SessionLocal = make_sessionmaker(engine)
    app.state.mcp_servers = {}  # version id -> hosted MCP server (snapshot cache)
    headers = _security_headers(settings)
    max_body = (settings.max_upload_mb + 1) * 1024 * 1024

    @app.middleware("http")
    async def platform_middleware(request: Request, call_next):
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > max_body:
            return JSONResponse({"error": "request body too large"}, status_code=413)
        request.state.csrf = request.cookies.get(settings.csrf_cookie) or new_csrf()
        response = await call_next(request)
        for k, v in headers.items():
            response.headers.setdefault(k, v)
        path = request.url.path
        if path.startswith(("/app", "/account", "/login", "/signup", "/invite", "/reset-password", "/admin")):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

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

    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    for r in (public.router, auth.router, account.router, dashboard.router, api.router, mcp.router):
        app.include_router(r)
    return app
