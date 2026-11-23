"""Request plumbing shared by all routes: DB sessions, auth, RBAC, CSRF, flash, rendering."""

from __future__ import annotations

import datetime as dt
import json
import secrets
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote, urlparse

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from markupsafe import Markup
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import security
from .config import Settings
from .models import ROLE_RANK, ApiToken, Membership, Organization, RateEvent, SecurityEvent, User, WebSession, utcnow

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))


def wclass(n: float, total: float) -> str:
    """CSS width class (w0..w100 in steps of 5): inline styles are blocked by our CSP."""
    if not n or not total:
        return "w0"
    return f"w{max(5, min(100, int(-(-n * 100 // total) + 4) // 5 * 5))}"


@pass_context
def csrf_field(ctx) -> Markup:
    return Markup('<input type="hidden" name="csrf_token" value="{}">').format(ctx.get("csrf", ""))


def error_box(error) -> Markup:
    return Markup('<div class="alert alert-error" role="alert">{}</div>').format(error) if error else Markup("")


def flash_box(flash) -> Markup:
    if not flash:
        return Markup("")
    kind = "error" if flash.get("k") == "error" else "info"
    return Markup('<div class="alert alert-{}" role="status">{}</div>').format(kind, flash.get("m", ""))


def decision(d) -> Markup:
    d = d or "allow"
    return Markup('<span class="badge b-{}">{}</span>').format(d, d)


def when(t) -> Markup:
    if not t:
        return Markup('<span class="muted">-</span>')
    return Markup('<span title="{} UTC">{}</span>').format(t.isoformat(timespec="seconds"), t.strftime("%Y-%m-%d %H:%M"))


templates.env.globals.update(wclass=wclass, csrf_field=csrf_field, error_box=error_box, flash_box=flash_box, decision=decision, when=when)


class Redirect(Exception):
    def __init__(self, url: str):
        self.url = url


def settings_of(request: Request) -> Settings:
    return request.app.state.settings


def totp_secret(request: Request, user: User) -> str | None:
    return request.app.state.cipher.decrypt(user.totp_secret)


def set_totp_secret(request: Request, user: User, secret: str | None) -> None:
    user.totp_secret = request.app.state.cipher.encrypt(secret)


def is_platform_admin(request: Request, user: User | None) -> bool:
    """Platform admins are configured by email AND must have proven they own that inbox."""
    return bool(user and user.email_verified_at and user.email in settings_of(request).platform_admin_emails)


def get_db(request: Request) -> Iterator[Session]:
    db = request.app.state.SessionLocal()
    try:
        yield db
    finally:
        db.close()


def client_ip(request: Request) -> str:
    return (request.client.host if request.client else "") or ""


def safe_next(url: str | None) -> str:
    """Only allow local redirects (no open redirect)."""
    if not url or not url.startswith("/") or url.startswith("//") or "\\" in url:
        return "/app"
    return url


# --------------------------------------------------------------------------- flash


def flash(response, message: str, kind: str = "info"):
    response.set_cookie("eb_flash", quote(json.dumps({"m": message[:300], "k": kind})), max_age=60, httponly=True, samesite="lax", path="/")
    return response


def redirect(url: str, message: str | None = None, kind: str = "info") -> RedirectResponse:
    resp = RedirectResponse(url, status_code=303)
    if message:
        flash(resp, message, kind)
    return resp


# --------------------------------------------------------------------------- CSRF (double submit + origin check)


def csrf_token(request: Request) -> str:
    return getattr(request.state, "csrf", "")


async def csrf_protect(request: Request) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    s = settings_of(request)
    origin = request.headers.get("origin") or request.headers.get("referer")
    if origin:
        o = urlparse(origin)
        b = urlparse(s.base_url)
        if (o.scheme, o.netloc) != (b.scheme, b.netloc):
            raise HTTPException(403, "Cross-origin form submission blocked")
    form = await request.form()
    sent = str(form.get("csrf_token") or "")
    cookie = request.cookies.get(s.csrf_cookie, "")
    if not sent or not cookie or not security.safe_equal(sent, cookie):
        raise HTTPException(403, "Your form expired. Go back, refresh the page and try again.")


def ensure_csrf_cookie(request: Request, response) -> None:
    s = settings_of(request)
    if not request.cookies.get(s.csrf_cookie):
        response.set_cookie(s.csrf_cookie, request.state.csrf, httponly=True, secure=s.secure, samesite="lax", path="/")


# --------------------------------------------------------------------------- sessions


def create_session(db: Session, request: Request, user: User, mfa_pending: bool, method: str = "password", org_id: int | None = None):
    s = settings_of(request)
    token = security.new_token()
    now = utcnow()
    if org_id is None:
        m = db.scalars(select(Membership).where(Membership.user_id == user.id).order_by(Membership.id)).first()
        org_id = m.org_id if m else None
    ws = WebSession(
        user_id=user.id, token_hash=security.digest(token), mfa_pending=mfa_pending, current_org_id=org_id,
        ip=client_ip(request), user_agent=(request.headers.get("user-agent") or "")[:300], auth_method=method,
        created_at=now, last_seen_at=now, expires_at=now + dt.timedelta(days=s.session_max_days),
    )
    db.add(ws)
    db.commit()
    return token, ws


def set_session_cookie(request: Request, response, token: str) -> None:
    s = settings_of(request)
    response.set_cookie(s.session_cookie, token, httponly=True, secure=s.secure, samesite="lax", path="/", max_age=s.session_max_days * 86400)


def clear_session_cookie(request: Request, response) -> None:
    response.delete_cookie(settings_of(request).session_cookie, path="/")


def load_session(request: Request, db: Session) -> WebSession | None:
    if hasattr(request.state, "web_session"):
        return request.state.web_session
    s = settings_of(request)
    token = request.cookies.get(s.session_cookie)
    ws = None
    if token:
        ws = db.scalars(select(WebSession).where(WebSession.token_hash == security.digest(token))).first()
        now = utcnow()
        if ws and (ws.expires_at < now or ws.last_seen_at < now - dt.timedelta(hours=s.session_idle_hours) or not ws.user.is_active):
            db.delete(ws)
            db.commit()
            ws = None
        elif ws and ws.last_seen_at < now - dt.timedelta(minutes=5):
            ws.last_seen_at = now
            db.commit()
    request.state.web_session = ws
    return ws


class Ctx:
    """The authenticated request context: user, session, active org and role."""

    def __init__(self, user: User, session: WebSession, org: Organization | None, role: str | None):
        self.user, self.session, self.org, self.role = user, session, org, role

    def can(self, min_role: str) -> bool:
        return self.role is not None and ROLE_RANK[self.role] >= ROLE_RANK[min_role]


def _ctx(request: Request, db: Session, allow_mfa_setup: bool = False) -> Ctx:
    ws = load_session(request, db)
    if ws is None:
        raise Redirect("/login?next=" + quote(request.url.path))
    if ws.mfa_pending:
        raise Redirect("/login/2fa")
    org = db.get(Organization, ws.current_org_id) if ws.current_org_id else None
    role = None
    if org:
        m = db.scalars(select(Membership).where(Membership.user_id == ws.user_id, Membership.org_id == org.id)).first()
        if m is None:
            org = None
        else:
            role = m.role
    sso_mfa = ws.auth_method.startswith("sso") and settings_of(request).oidc_trust_idp_mfa
    if org and org.require_2fa and not ws.user.totp_enabled and not sso_mfa and not allow_mfa_setup:
        raise Redirect("/account?require_2fa=1")
    return Ctx(ws.user, ws, org, role)


def require_user(request: Request, db: Session = Depends(get_db)) -> Ctx:
    return _ctx(request, db, allow_mfa_setup=True)


def require_member(min_role: str = "viewer"):
    def dep(request: Request, db: Session = Depends(get_db)) -> Ctx:
        ctx = _ctx(request, db)
        if ctx.org is None:
            raise Redirect("/app/no-organization")
        if not ctx.can(min_role):
            raise HTTPException(403, f"This needs the {min_role} role or higher.")
        return ctx

    return dep


# --------------------------------------------------------------------------- rate limiting


def rate_limited(db: Session, key: str, limit: int, per_seconds: int) -> bool:
    """True when ``key`` already used ``limit`` slots in the window; otherwise records one.

    Stored in the database so the limit holds across worker processes and instances.
    """
    from sqlalchemy import func

    key = key[:200]
    since = utcnow() - dt.timedelta(seconds=per_seconds)
    used = db.scalar(select(func.count(RateEvent.id)).where(RateEvent.key == key, RateEvent.created_at > since)) or 0
    if used >= limit:
        return True
    db.add(RateEvent(key=key))
    db.commit()
    return False


def enforce_rate(db: Session, key: str, limit: int, per_seconds: int) -> None:
    if rate_limited(db, key, limit, per_seconds):
        raise HTTPException(429, "Too many requests. Slow down and retry shortly.", headers={"Retry-After": str(min(per_seconds, 60))})


# --------------------------------------------------------------------------- API tokens


def api_token(request: Request, db: Session, scope: str | None) -> ApiToken:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(401, "Missing bearer token", headers={"WWW-Authenticate": 'Bearer realm="enterprise-brain"'})
    tok = db.scalars(select(ApiToken).where(ApiToken.token_hash == security.digest(auth[7:].strip()))).first()
    now = utcnow()
    if tok is None or tok.revoked_at or (tok.expires_at and tok.expires_at < now):
        raise HTTPException(401, "Invalid, expired or revoked token", headers={"WWW-Authenticate": 'Bearer error="invalid_token"'})
    if scope is not None and scope not in (tok.scopes or []):
        raise HTTPException(403, f"Token lacks the '{scope}' scope", headers={"WWW-Authenticate": f'Bearer error="insufficient_scope" scope="{scope}"'})
    if not tok.last_used_at or tok.last_used_at < now - dt.timedelta(minutes=1):
        tok.last_used_at = now
        db.commit()
    return tok


# --------------------------------------------------------------------------- audit of admin/security actions


def log_security(db: Session, request: Request, action: str, user: User | None = None, org_id: int | None = None, actor: str | None = None, **detail: Any) -> None:
    db.add(SecurityEvent(org_id=org_id, user_id=user.id if user else None, actor=actor or (user.email if user else ""), action=action, detail=detail, ip=client_ip(request)))
    db.commit()


# --------------------------------------------------------------------------- rendering


def render(request: Request, name: str, ctx: dict[str, Any] | None = None, status: int = 200, auth: Ctx | None = None):
    s = settings_of(request)
    flash_msg = None
    raw = request.cookies.get("eb_flash")
    if raw:
        try:
            from urllib.parse import unquote

            flash_msg = json.loads(unquote(raw))
        except ValueError:
            flash_msg = None
    data = {
        "request": request,
        "settings": s,
        "csrf": csrf_token(request),
        "auth": auth,
        "flash": flash_msg,
        "year": dt.date.today().year,
    }
    if auth is not None:
        db = request.app.state.SessionLocal()
        try:
            data["orgs"] = [(m.org.slug, m.org.name, m.org_id) for m in db.scalars(select(Membership).where(Membership.user_id == auth.user.id)).all()]
        finally:
            db.close()
    data.update(ctx or {})
    resp = templates.TemplateResponse(request, name, data, status_code=status)
    if raw:
        resp.delete_cookie("eb_flash", path="/")
    ensure_csrf_cookie(request, resp)
    return resp


def new_csrf() -> str:
    return secrets.token_urlsafe(32)
