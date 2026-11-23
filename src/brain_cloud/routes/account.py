"""Self-service account security: profile, password, TOTP 2FA, recovery codes, sessions."""

from __future__ import annotations

import segno
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import security
from ..models import Membership, Organization, User, WebSession
from ..web import Ctx, csrf_protect, get_db, log_security, redirect, render, require_user, set_totp_secret, settings_of, totp_secret

router = APIRouter(prefix="/account")


def _page(request: Request, ctx: Ctx, db: Session, status: int = 200, **extra):
    user = db.get(User, ctx.user.id)
    sessions = db.scalars(select(WebSession).where(WebSession.user_id == user.id, WebSession.mfa_pending.is_(False)).order_by(WebSession.last_seen_at.desc())).all()
    orgs_requiring = db.scalars(select(Organization).join(Membership, Membership.org_id == Organization.id).where(Membership.user_id == user.id, Organization.require_2fa.is_(True))).all()
    data = {"user": user, "sessions": sessions, "current_id": ctx.session.id, "require_2fa": [o.name for o in orgs_requiring], "nav": "account"}
    if user.totp_secret and not user.totp_enabled:
        seed = totp_secret(request, user)
        uri = security.totp_uri(seed, user.email, settings_of(request).site_name)
        data["setup"] = {"secret": seed, "qr": segno.make(uri, error="m").svg_data_uri(scale=5, dark="#0f172a", light="#ffffff")}
    data.update(extra)
    resp = render(request, "app/account.html", data, status=status, auth=ctx)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("")
def account(request: Request, ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    return _page(request, ctx, db)


@router.post("/profile", dependencies=[Depends(csrf_protect)])
def profile(request: Request, name: str = Form(""), ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    user = db.get(User, ctx.user.id)
    user.name = name.strip()[:200]
    db.commit()
    return redirect("/account", "Profile saved.")


@router.post("/password", dependencies=[Depends(csrf_protect)])
def change_password(request: Request, current: str = Form(""), new: str = Form(""), ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    user = db.get(User, ctx.user.id)
    if user.password_hash and not security.verify_password(current, user.password_hash):
        return _page(request, ctx, db, 400, password_error="Your current password is incorrect.")  # noqa: S106 - a message, not a password
    problem = security.password_problem(new, user.email)
    if problem:
        return _page(request, ctx, db, 400, password_error=problem)
    user.password_hash = security.hash_password(new)
    for ws in db.scalars(select(WebSession).where(WebSession.user_id == user.id, WebSession.id != ctx.session.id)).all():
        db.delete(ws)  # other devices must sign in again
    db.commit()
    log_security(db, request, "password_changed", user)
    return redirect("/account", "Password changed. Other sessions were signed out.")


@router.post("/2fa/start", dependencies=[Depends(csrf_protect)])
def twofa_start(request: Request, ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    user = db.get(User, ctx.user.id)
    if user.totp_enabled:
        return redirect("/account", "Two-factor authentication is already on.")
    set_totp_secret(request, user, security.new_totp_secret())
    user.totp_last_counter = 0
    db.commit()
    return redirect("/account#2fa")


@router.post("/2fa/confirm", dependencies=[Depends(csrf_protect)])
def twofa_confirm(request: Request, code: str = Form(""), ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    user = db.get(User, ctx.user.id)
    if not user.totp_secret or user.totp_enabled:
        return redirect("/account")
    counter = security.verify_totp(totp_secret(request, user), code, 0)
    if counter is None:
        return _page(request, ctx, db, 400, twofa_error="That code didn't match. Make sure your phone's clock is correct and try the newest code.")
    codes = security.new_recovery_codes()
    user.totp_enabled = True
    user.totp_last_counter = counter
    user.recovery_codes = [security.digest(c) for c in codes]
    db.commit()
    log_security(db, request, "2fa_enabled", user)
    return _page(request, ctx, db, recovery_codes=codes)


@router.post("/2fa/recovery-codes", dependencies=[Depends(csrf_protect)])
def regenerate_codes(request: Request, code: str = Form(""), ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    user = db.get(User, ctx.user.id)
    counter = security.verify_totp(totp_secret(request, user) or "", code, user.totp_last_counter) if user.totp_enabled else None
    if counter is None:
        return _page(request, ctx, db, 400, twofa_error="Enter a current code from your authenticator app to generate new recovery codes.")
    user.totp_last_counter = counter
    codes = security.new_recovery_codes()
    user.recovery_codes = [security.digest(c) for c in codes]
    db.commit()
    log_security(db, request, "recovery_codes_regenerated", user)
    return _page(request, ctx, db, recovery_codes=codes)


@router.post("/2fa/disable", dependencies=[Depends(csrf_protect)])
def twofa_disable(request: Request, password: str = Form(""), code: str = Form(""), ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    user = db.get(User, ctx.user.id)
    required = db.scalars(select(Organization).join(Membership, Membership.org_id == Organization.id).where(Membership.user_id == user.id, Organization.require_2fa.is_(True))).first()
    if required:
        return _page(request, ctx, db, 400, twofa_error=f"{required.name} requires two-factor authentication, so it can't be turned off.")
    pw_ok = security.verify_password(password, user.password_hash) if user.password_hash else True
    counter = security.verify_totp(totp_secret(request, user) or "", code, user.totp_last_counter)
    if not pw_ok or counter is None:
        return _page(request, ctx, db, 400, twofa_error="Enter your password and a current authenticator code to turn off two-factor authentication.")
    user.totp_enabled = False
    set_totp_secret(request, user, None)
    user.recovery_codes = []
    db.commit()
    log_security(db, request, "2fa_disabled", user)
    return redirect("/account", "Two-factor authentication turned off.")


@router.post("/sessions/{sid}/revoke", dependencies=[Depends(csrf_protect)])
def revoke_session(sid: int, request: Request, ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    ws = db.get(WebSession, sid)
    if ws is None or ws.user_id != ctx.user.id:
        raise HTTPException(404, "No such session.")
    db.delete(ws)
    db.commit()
    log_security(db, request, "session_revoked", ctx.user)
    return redirect("/account" if sid != ctx.session.id else "/login", "Session signed out.")


@router.post("/sessions/revoke-others", dependencies=[Depends(csrf_protect)])
def revoke_others(request: Request, ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    n = 0
    for ws in db.scalars(select(WebSession).where(WebSession.user_id == ctx.user.id, WebSession.id != ctx.session.id)).all():
        db.delete(ws)
        n += 1
    db.commit()
    log_security(db, request, "sessions_revoked", ctx.user, count=n)
    return redirect("/account", f"Signed out {n} other session(s).")
