"""Authentication: sign-up, login with lockout, TOTP 2FA, email verification,
password reset, invitations and OpenID Connect single sign-on."""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import secrets
import time
from urllib.parse import quote, urlencode

import httpx
from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import mailer, security
from ..models import Invite, LoginAttempt, Membership, OneTimeToken, Organization, User, WebSession, utcnow
from ..web import (
    clear_session_cookie,
    client_ip,
    create_session,
    csrf_protect,
    get_db,
    load_session,
    totp_secret,
    log_security,
    rate_limited,
    redirect,
    render,
    safe_next,
    set_session_cookie,
    settings_of,
)

router = APIRouter()
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
LOCK_AFTER = 8
LOCK_MINUTES = 15
IP_FAILURES_PER_15MIN = 40


def throttle(db: Session, key: str, limit: int, per_seconds: int) -> bool:
    """Shared (database-backed) sliding window; True when the caller must be refused."""
    return rate_limited(db, key, limit, per_seconds)


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "org"


def unique_slug(db: Session, name: str) -> str:
    base = slugify(name)
    slug, n = base, 2
    while db.scalars(select(Organization).where(Organization.slug == slug)).first():
        slug, n = f"{base}-{n}", n + 1
    return slug


def send_verification(request: Request, db: Session, user: User) -> None:
    token = security.new_token()
    db.add(OneTimeToken(user_id=user.id, purpose="verify_email", token_hash=security.digest(token), expires_at=utcnow() + dt.timedelta(days=2)))
    db.commit()
    s = settings_of(request)
    mailer.send(s, user.email, "Confirm your email", f"Hi {user.name or 'there'},\n\nConfirm your email address:\n{s.base_url}/verify-email/{token}\n\nThe link expires in 48 hours.")


def signup_allowed(db: Session, request: Request) -> bool:
    mode = settings_of(request).signup_mode
    if mode == "open":
        return True
    if mode == "bootstrap":
        return db.scalar(select(func.count(User.id))) == 0
    return False


def finish_login(request: Request, db: Session, user: User, method: str, next_url: str):
    user.last_login_at = utcnow()
    user.failed_logins = 0
    user.locked_until = None
    db.commit()
    # Local 2FA applies to SSO sign-ins too, unless the operator trusts the IdP to enforce MFA.
    pending = user.totp_enabled and (method == "password" or not settings_of(request).oidc_trust_idp_mfa)
    token, ws = create_session(db, request, user, mfa_pending=pending, method=method)
    resp = redirect(f"/login/2fa?next={quote(next_url)}" if pending else next_url)
    set_session_cookie(request, resp, token)
    if not pending:
        log_security(db, request, "login", user, ws.current_org_id, method=method)
    return resp


# --------------------------------------------------------------------------- sign-up


@router.get("/signup")
def signup_form(request: Request, db: Session = Depends(get_db)):
    return render(request, "auth/signup.html", {"allowed": signup_allowed(db, request), "values": {}})


@router.post("/signup", dependencies=[Depends(csrf_protect)])
def signup(request: Request, name: str = Form(""), email: str = Form(""), password: str = Form(""), org_name: str = Form(""), db: Session = Depends(get_db)):
    values = {"name": name, "email": email, "org_name": org_name}
    if not signup_allowed(db, request):
        return render(request, "auth/signup.html", {"allowed": False, "values": values}, 403)
    if throttle(db, "signup:" + client_ip(request), 5, 3600):
        return render(request, "auth/signup.html", {"allowed": True, "values": values, "error": "Too many sign-ups from your network. Try again later."}, 429)
    email = email.strip().lower()
    error = None
    if not name.strip() or not org_name.strip():
        error = "Enter your name and your organisation's name."
    elif not EMAIL_RE.match(email):
        error = "Enter a valid email address."
    else:
        error = security.password_problem(password, email)
    if error is None and db.scalars(select(User).where(User.email == email)).first():
        error = "An account with this email already exists. Sign in instead."
    if error:
        return render(request, "auth/signup.html", {"allowed": True, "values": values, "error": error}, 400)
    user = User(email=email, name=name.strip()[:200], password_hash=security.hash_password(password))
    org = Organization(name=org_name.strip()[:200], slug=unique_slug(db, org_name))
    db.add_all([user, org])
    db.flush()
    db.add(Membership(user_id=user.id, org_id=org.id, role="owner"))
    db.commit()
    log_security(db, request, "signup", user, org.id)
    send_verification(request, db, user)
    return finish_login(request, db, user, "password", "/app")


# --------------------------------------------------------------------------- login / logout


@router.get("/login")
def login_form(request: Request, next: str = "/app", db: Session = Depends(get_db)):
    ws = load_session(request, db)
    if ws and not ws.mfa_pending:
        return redirect(safe_next(next))
    return render(request, "auth/login.html", {"next": safe_next(next), "email": "", "signup": signup_allowed(db, request)})


@router.post("/login", dependencies=[Depends(csrf_protect)])
def login(request: Request, email: str = Form(""), password: str = Form(""), next: str = Form("/app"), db: Session = Depends(get_db)):
    email = email.strip().lower()
    ip = client_ip(request)
    nxt = safe_next(next)
    ctx = {"next": nxt, "email": email, "signup": signup_allowed(db, request)}
    since = utcnow() - dt.timedelta(minutes=15)
    ip_failures = db.scalar(select(func.count(LoginAttempt.id)).where(LoginAttempt.ip == ip, LoginAttempt.success.is_(False), LoginAttempt.created_at > since))
    if ip_failures >= IP_FAILURES_PER_15MIN:
        return render(request, "auth/login.html", dict(ctx, error="Too many failed sign-ins from your network. Wait 15 minutes."), 429)
    user = db.scalars(select(User).where(User.email == email)).first()
    if user and user.locked_until and user.locked_until > utcnow():
        security.verify_password(password, None)
        mins = int((user.locked_until - utcnow()).total_seconds() // 60) + 1
        return render(request, "auth/login.html", dict(ctx, error=f"Too many failed attempts. Try again in {mins} minutes or reset your password."), 429)
    # Always run the KDF (even for unknown emails) so timing doesn't reveal which accounts exist.
    pw_ok = security.verify_password(password, user.password_hash if user else None)
    ok = bool(user and user.is_active and pw_ok)
    db.add(LoginAttempt(email=email, ip=ip, success=ok))
    db.commit()
    if ok and security.needs_rehash(user.password_hash):
        user.password_hash = security.hash_password(password)  # transparent upgrade (e.g. scrypt -> Argon2id)
        db.commit()
    if not ok:
        if user:
            user.failed_logins += 1
            if user.failed_logins >= LOCK_AFTER:
                user.locked_until = utcnow() + dt.timedelta(minutes=LOCK_MINUTES)
                user.failed_logins = 0
                db.commit()
                log_security(db, request, "account_locked", user)
            else:
                db.commit()
            log_security(db, request, "login_failed", user)
        return render(request, "auth/login.html", dict(ctx, error="Incorrect email or password."), 401)
    return finish_login(request, db, user, "password", nxt)


@router.get("/login/2fa")
def twofa_form(request: Request, next: str = "/app", db: Session = Depends(get_db)):
    ws = load_session(request, db)
    if ws is None:
        return redirect("/login")
    if not ws.mfa_pending:
        return redirect(safe_next(next))
    return render(request, "auth/2fa.html", {"next": safe_next(next)})


@router.post("/login/2fa", dependencies=[Depends(csrf_protect)])
def twofa(request: Request, code: str = Form(""), next: str = Form("/app"), db: Session = Depends(get_db)):
    ws = load_session(request, db)
    if ws is None or not ws.mfa_pending:
        return redirect("/login")
    user = ws.user
    since = utcnow() - dt.timedelta(minutes=15)
    key = user.email + ":2fa"
    failures = db.scalar(select(func.count(LoginAttempt.id)).where(LoginAttempt.email == key, LoginAttempt.success.is_(False), LoginAttempt.created_at > since))
    if failures >= 5:
        db.delete(ws)
        db.commit()
        log_security(db, request, "2fa_lockout", user)
        resp = redirect("/login", "Too many wrong codes. Sign in again in 15 minutes.", "error")
        clear_session_cookie(request, resp)
        return resp
    method = None
    counter = security.verify_totp(totp_secret(request, user) or "", code, user.totp_last_counter)
    if counter is not None:
        user.totp_last_counter = counter
        method = "totp"
    else:
        rc = security.digest(security.normalise_recovery(code))
        if rc in (user.recovery_codes or []):
            user.recovery_codes = [c for c in user.recovery_codes if c != rc]
            method = "recovery_code"
    db.add(LoginAttempt(email=key, ip=client_ip(request), success=method is not None))
    db.commit()
    if method is None:
        return render(request, "auth/2fa.html", {"next": safe_next(next), "error": "That code didn't work. Check your authenticator's clock."}, 401)
    org_id = ws.current_org_id
    db.delete(ws)  # rotate: the pre-2FA session token is never upgraded in place
    db.commit()
    first = ws.auth_method if ws.auth_method in ("password", "sso") else "password"
    token, new_ws = create_session(db, request, user, mfa_pending=False, method=f"{first}+{method}", org_id=org_id)
    log_security(db, request, "login", user, org_id, method=f"{first}+{method}", recovery_codes_left=len(user.recovery_codes or []))
    resp = redirect(safe_next(next), "Recovery code used. Generate new codes in your account settings." if method == "recovery_code" else None)
    set_session_cookie(request, resp, token)
    return resp


@router.post("/logout", dependencies=[Depends(csrf_protect)])
def logout(request: Request, db: Session = Depends(get_db)):
    ws = load_session(request, db)
    if ws:
        user = ws.user
        db.delete(ws)
        db.commit()
        log_security(db, request, "logout", user)
    resp = redirect("/", "You're signed out.")
    clear_session_cookie(request, resp)
    return resp


# --------------------------------------------------------------------------- email verification & password reset


def _consume(db: Session, token: str, purpose: str) -> OneTimeToken | None:
    ott = db.scalars(select(OneTimeToken).where(OneTimeToken.token_hash == security.digest(token), OneTimeToken.purpose == purpose)).first()
    if ott is None or ott.used_at or ott.expires_at < utcnow():
        return None
    return ott


@router.get("/verify-email/{token}")
def verify_email(token: str, request: Request, db: Session = Depends(get_db)):
    ott = _consume(db, token, "verify_email")
    if ott is None:
        return render(request, "auth/message.html", {"title": "Link expired", "message": "This verification link is invalid or has expired. Sign in and request a new one."}, 400)
    ott.used_at = utcnow()
    ott.user.email_verified_at = utcnow()
    db.commit()
    return redirect("/app", "Email confirmed. Thanks!")


@router.post("/account/resend-verification", dependencies=[Depends(csrf_protect)])
def resend_verification(request: Request, db: Session = Depends(get_db)):
    ws = load_session(request, db)
    if ws is None:
        return redirect("/login")
    if throttle(db, "verify:" + str(ws.user_id), 3, 3600):
        return redirect("/account", "Please wait before requesting another email.", "error")
    if not ws.user.email_verified_at:
        send_verification(request, db, ws.user)
    return redirect("/account", "Verification email sent.")


@router.get("/forgot-password")
def forgot_form(request: Request):
    return render(request, "auth/forgot.html", {})


@router.post("/forgot-password", dependencies=[Depends(csrf_protect)])
def forgot(request: Request, email: str = Form(""), db: Session = Depends(get_db)):
    email = email.strip().lower()
    if not throttle(db, "reset:" + client_ip(request), 5, 3600) and not throttle(db, "reset:" + email, 3, 3600):
        user = db.scalars(select(User).where(User.email == email, User.is_active.is_(True))).first()
        if user:
            token = security.new_token()
            db.add(OneTimeToken(user_id=user.id, purpose="reset_password", token_hash=security.digest(token), expires_at=utcnow() + dt.timedelta(hours=1)))
            db.commit()
            s = settings_of(request)
            mailer.send(s, user.email, "Reset your password", f"Someone asked to reset the password for {user.email}.\n\nReset it here (valid for 1 hour):\n{s.base_url}/reset-password/{token}\n\nIf this wasn't you, ignore this email.")
            log_security(db, request, "password_reset_requested", user)
    # Same answer whether or not the account exists (no account enumeration).
    return render(request, "auth/message.html", {"title": "Check your email", "message": "If an account exists for that address, we've sent a link to reset the password. It expires in one hour."})


@router.get("/reset-password/{token}")
def reset_form(token: str, request: Request, db: Session = Depends(get_db)):
    if _consume(db, token, "reset_password") is None:
        return render(request, "auth/message.html", {"title": "Link expired", "message": "This reset link is invalid or has expired. Request a new one."}, 400)
    return render(request, "auth/reset.html", {"token": token})


@router.post("/reset-password/{token}", dependencies=[Depends(csrf_protect)])
def reset(token: str, request: Request, password: str = Form(""), db: Session = Depends(get_db)):
    ott = _consume(db, token, "reset_password")
    if ott is None:
        return render(request, "auth/message.html", {"title": "Link expired", "message": "This reset link is invalid or has expired."}, 400)
    problem = security.password_problem(password, ott.user.email)
    if problem:
        return render(request, "auth/reset.html", {"token": token, "error": problem}, 400)
    user = ott.user
    user.password_hash = security.hash_password(password)
    user.failed_logins = 0
    user.locked_until = None
    user.email_verified_at = user.email_verified_at or utcnow()  # they proved control of the inbox
    ott.used_at = utcnow()
    for ws in db.scalars(select(WebSession).where(WebSession.user_id == user.id)).all():
        db.delete(ws)  # sign out everywhere
    db.commit()
    log_security(db, request, "password_reset", user)
    return redirect("/login", "Password updated. Sign in with your new password.")


# --------------------------------------------------------------------------- invitations


def _invite(db: Session, token: str) -> Invite | None:
    inv = db.scalars(select(Invite).where(Invite.token_hash == security.digest(token))).first()
    if inv is None or inv.accepted_at or inv.expires_at < utcnow():
        return None
    return inv


@router.get("/invite/{token}")
def invite_page(token: str, request: Request, db: Session = Depends(get_db)):
    inv = _invite(db, token)
    if inv is None:
        return render(request, "auth/message.html", {"title": "Invitation expired", "message": "This invitation is invalid, expired or already used. Ask your admin for a new one."}, 400)
    ws = load_session(request, db)
    existing = db.scalars(select(User).where(User.email == inv.email)).first()
    return render(request, "auth/invite.html", {"invite": inv, "org": inv.org, "token": token, "signed_in": ws.user if ws and not ws.mfa_pending else None, "existing": existing is not None})


@router.post("/invite/{token}", dependencies=[Depends(csrf_protect)])
def invite_accept(token: str, request: Request, name: str = Form(""), password: str = Form(""), db: Session = Depends(get_db)):
    inv = _invite(db, token)
    if inv is None:
        return render(request, "auth/message.html", {"title": "Invitation expired", "message": "This invitation is invalid, expired or already used."}, 400)
    ws = load_session(request, db)
    user = db.scalars(select(User).where(User.email == inv.email)).first()
    new_session = None
    if ws and not ws.mfa_pending:
        if ws.user.email != inv.email:
            return render(request, "auth/message.html", {"title": "Wrong account", "message": f"This invitation is for {inv.email}. Sign out and open the link again."}, 403)
        user = ws.user
    elif user:
        return redirect(f"/login?next=/invite/{token}", "Sign in to accept the invitation.")
    else:
        problem = security.password_problem(password, inv.email) or (None if name.strip() else "Enter your name.")
        if problem:
            return render(request, "auth/invite.html", {"invite": inv, "org": inv.org, "token": token, "signed_in": None, "existing": False, "error": problem}, 400)
        user = User(email=inv.email, name=name.strip()[:200], password_hash=security.hash_password(password), email_verified_at=utcnow())
        db.add(user)
        db.flush()
        new_session = True
    if not db.scalars(select(Membership).where(Membership.user_id == user.id, Membership.org_id == inv.org_id)).first():
        db.add(Membership(user_id=user.id, org_id=inv.org_id, role=inv.role))
    inv.accepted_at = utcnow()
    user.email_verified_at = user.email_verified_at or utcnow()
    db.commit()
    log_security(db, request, "invite_accepted", user, inv.org_id, role=inv.role)
    if new_session:
        tok, _ = create_session(db, request, user, mfa_pending=False, org_id=inv.org_id)
        resp = redirect("/app", f"Welcome to {inv.org.name}!")
        set_session_cookie(request, resp, tok)
        return resp
    ws.current_org_id = inv.org_id
    db.commit()
    return redirect("/app", f"You've joined {inv.org.name}.")


# --------------------------------------------------------------------------- OpenID Connect SSO

_discovery: dict[str, tuple[float, dict]] = {}


def oidc_config(issuer: str) -> dict:
    cached = _discovery.get(issuer)
    if cached and cached[0] > time.time():
        return cached[1]
    resp = httpx.get(issuer + "/.well-known/openid-configuration", timeout=10)
    resp.raise_for_status()
    cfg = resp.json()
    if cfg.get("issuer", "").rstrip("/") != issuer.rstrip("/"):
        raise RuntimeError("OIDC discovery issuer mismatch")
    _discovery[issuer] = (time.time() + 3600, cfg)
    return cfg


def _b64json(part: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


@router.get("/auth/oidc/start")
def oidc_start(request: Request, next: str = "/app"):
    s = settings_of(request)
    if not s.oidc_enabled:
        return redirect("/login", "Single sign-on is not configured.", "error")
    try:
        cfg = oidc_config(s.oidc_issuer)
    except (httpx.HTTPError, RuntimeError, ValueError):
        return redirect("/login", "The identity provider is unreachable. Try again shortly.", "error")
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    verifier, challenge = security.pkce_pair()
    params = {
        "response_type": "code", "client_id": s.oidc_client_id, "redirect_uri": s.base_url + "/auth/oidc/callback",
        "scope": "openid email profile", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256",
    }
    resp = redirect(cfg["authorization_endpoint"] + "?" + urlencode(params))
    cookie = security.sign({"state": state, "nonce": nonce, "verifier": verifier, "next": safe_next(next)}, s.secret_key, 600)
    resp.set_cookie("eb_oidc", cookie, max_age=600, httponly=True, secure=s.secure, samesite="lax", path="/auth/oidc")
    return resp


@router.get("/auth/oidc/callback")
def oidc_callback(request: Request, code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    s = settings_of(request)
    fail = lambda msg: render(request, "auth/message.html", {"title": "Single sign-on failed", "message": msg}, 400)  # noqa: E731
    saved = security.unsign(request.cookies.get("eb_oidc", ""), s.secret_key)
    if error:
        return fail(f"The identity provider returned: {error}.")
    if not saved or not code or not security.safe_equal(saved["state"], state):
        return fail("The sign-in request expired or was tampered with. Start again.")
    try:
        cfg = oidc_config(s.oidc_issuer)
        tok = httpx.post(cfg["token_endpoint"], data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": s.base_url + "/auth/oidc/callback",
            "client_id": s.oidc_client_id, "client_secret": s.oidc_client_secret, "code_verifier": saved["verifier"],
        }, headers={"Accept": "application/json"}, timeout=10)
        tok.raise_for_status()
        id_token = tok.json()["id_token"]
        # The ID token came straight from the token endpoint over TLS, so per OIDC Core 3.1.3.7
        # TLS authenticates the issuer; we still validate every claim.
        claims = _b64json(id_token.split(".")[1])
    except (httpx.HTTPError, KeyError, ValueError, IndexError, RuntimeError):
        return fail("Could not complete sign-in with the identity provider.")
    aud = claims.get("aud")
    auds = aud if isinstance(aud, list) else [aud]
    if claims.get("iss", "").rstrip("/") != s.oidc_issuer.rstrip("/") or s.oidc_client_id not in auds:
        return fail("The identity token was not issued for this application.")
    if claims.get("exp", 0) < time.time() - 60 or not security.safe_equal(str(claims.get("nonce", "")), saved["nonce"]):
        return fail("The identity token is expired or replayed.")
    email = str(claims.get("email", "")).lower()
    if not email or claims.get("email_verified") is False:
        return fail("Your identity provider did not share a verified email address.")
    domain = email.split("@")[-1]
    if s.oidc_allowed_domains and domain not in s.oidc_allowed_domains:
        log_security(db, request, "sso_denied_domain", actor=email, domain=domain)
        return fail(f"Accounts from {domain} can't sign in here.")
    user = db.scalars(select(User).where(User.email == email)).first()
    if user is None:
        user = User(email=email, name=str(claims.get("name") or email.split("@")[0])[:200], email_verified_at=utcnow())
        db.add(user)
        db.flush()
    elif not user.is_active:
        return fail("This account is disabled.")
    user.email_verified_at = user.email_verified_at or utcnow()
    if s.oidc_default_org:
        org = db.scalars(select(Organization).where(Organization.slug == s.oidc_default_org)).first()
        if org and not db.scalars(select(Membership).where(Membership.user_id == user.id, Membership.org_id == org.id)).first():
            db.add(Membership(user_id=user.id, org_id=org.id, role=s.oidc_default_role))
    db.commit()
    # SSO counts as the strong factor (the IdP enforces MFA), so no local 2FA prompt.
    resp = finish_login(request, db, user, "sso", saved.get("next") or "/app")
    resp.delete_cookie("eb_oidc", path="/auth/oidc")
    return resp
