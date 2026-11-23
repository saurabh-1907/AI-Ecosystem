"""The signed-in product: overview, brains, memory review, audit analytics, org settings."""

from __future__ import annotations

import collections
import datetime as dt

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from brain.memory import MemoryStore

from .. import mailer, security
from ..models import (
    ROLE_RANK,
    ROLES,
    SCOPES,
    ApiToken,
    AuditEvent,
    Brain,
    BrainVersion,
    Invite,
    MemoryProposal,
    Membership,
    Organization,
    SecurityEvent,
    User,
    utcnow,
)
from ..storage import snapshot_root
from ..web import Ctx, csrf_protect, get_db, log_security, redirect, render, require_member, require_user, settings_of
from .auth import EMAIL_RE, unique_slug

router = APIRouter(prefix="/app")


def _brains(db: Session, org_id: int) -> list[tuple[Brain, BrainVersion | None]]:
    rows = db.scalars(select(Brain).where(Brain.org_id == org_id).order_by(Brain.slug)).all()
    return [(b, db.get(BrainVersion, b.latest_version_id) if b.latest_version_id else None) for b in rows]


# --------------------------------------------------------------------------- overview


@router.get("")
def overview(request: Request, ctx: Ctx = Depends(require_member()), db: Session = Depends(get_db)):
    since = utcnow() - dt.timedelta(days=7)
    org_id = ctx.org.id
    events = db.scalar(select(func.count(AuditEvent.id)).where(AuditEvent.org_id == org_id, AuditEvent.ts > since)) or 0
    blocks = db.scalar(select(func.count(AuditEvent.id)).where(AuditEvent.org_id == org_id, AuditEvent.ts > since, AuditEvent.decision.in_(("deny", "ask")))) or 0
    harnesses = db.execute(select(AuditEvent.harness, func.count(AuditEvent.id)).where(AuditEvent.org_id == org_id, AuditEvent.ts > since).group_by(AuditEvent.harness)).all()
    pending = db.scalar(select(func.count(MemoryProposal.id)).where(MemoryProposal.org_id == org_id, MemoryProposal.status == "pending")) or 0
    members = db.scalar(select(func.count(Membership.id)).where(Membership.org_id == org_id)) or 0
    tokens = db.scalar(select(func.count(ApiToken.id)).where(ApiToken.org_id == org_id, ApiToken.revoked_at.is_(None))) or 0
    recent = db.scalars(select(AuditEvent).where(AuditEvent.org_id == org_id, AuditEvent.decision.in_(("deny", "ask"))).order_by(AuditEvent.ts.desc()).limit(6)).all()
    brains = _brains(db, org_id)
    steps = [
        ("Create an API token", tokens > 0, "/app/settings/tokens"),
        ("Publish your first brain", bool(brains), "/app/brains"),
        ("Send hook audit events", events > 0, "/app/audit"),
        ("Invite your team", members > 1, "/app/settings/members"),
    ]
    return render(request, "app/overview.html", {
        "brains": brains, "events": events, "blocks": blocks, "harnesses": sorted(harnesses, key=lambda r: -r[1]), "pending": pending,
        "members": members, "recent": recent, "steps": steps, "nav": "overview",
    }, auth=ctx)


@router.get("/no-organization")
def no_org(request: Request, ctx: Ctx = Depends(require_user)):
    if ctx.org:
        return redirect("/app")
    open_signup = settings_of(request).signup_mode == "open"
    return render(request, "app/no_org.html", {"can_create": open_signup}, auth=ctx)


@router.post("/organizations", dependencies=[Depends(csrf_protect)])
def create_org(request: Request, name: str = Form(""), ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    if settings_of(request).signup_mode != "open":
        raise HTTPException(403, "Creating organisations is disabled on this deployment.")
    if not name.strip():
        return redirect("/app/no-organization", "Enter an organisation name.", "error")
    org = Organization(name=name.strip()[:200], slug=unique_slug(db, name))
    db.add(org)
    db.flush()
    db.add(Membership(user_id=ctx.user.id, org_id=org.id, role="owner"))
    ws = db.merge(ctx.session)
    ws.current_org_id = org.id
    db.commit()
    log_security(db, request, "org_created", ctx.user, org.id)
    return redirect("/app", f"Created {org.name}.")


@router.post("/switch-org", dependencies=[Depends(csrf_protect)])
def switch_org(request: Request, org_id: int = Form(...), ctx: Ctx = Depends(require_user), db: Session = Depends(get_db)):
    m = db.scalars(select(Membership).where(Membership.user_id == ctx.user.id, Membership.org_id == org_id)).first()
    if m is None:
        raise HTTPException(403, "Not a member of that organisation.")
    ws = db.merge(ctx.session)
    ws.current_org_id = org_id
    db.commit()
    return redirect("/app")


# --------------------------------------------------------------------------- brains


@router.get("/brains")
def brains(request: Request, ctx: Ctx = Depends(require_member()), db: Session = Depends(get_db)):
    return render(request, "app/brains.html", {"brains": _brains(db, ctx.org.id), "nav": "brains"}, auth=ctx)


@router.get("/brains/{slug}")
def brain_detail(slug: str, request: Request, ctx: Ctx = Depends(require_member()), db: Session = Depends(get_db)):
    b = db.scalars(select(Brain).where(Brain.org_id == ctx.org.id, Brain.slug == slug)).first()
    if b is None:
        raise HTTPException(404, "No such brain.")
    versions = db.scalars(select(BrainVersion).where(BrainVersion.brain_id == b.id).order_by(BrainVersion.number.desc()).limit(20)).all()
    latest = versions[0] if versions else None
    grouped: dict[tuple, list[str]] = collections.OrderedDict()
    for r in (latest.report if latest else []):
        if r["status"] != "ok":
            grouped.setdefault((r["status"], r["item"], r["note"]), []).append(r["target"])
    ok_count = sum(1 for r in (latest.report if latest else []) if r["status"] == "ok")
    mcp_url = f"{settings_of(request).base_url}/mcp/{ctx.org.slug}/{b.slug}"
    return render(request, "app/brain.html", {"brain": b, "latest": latest, "versions": versions, "issues": grouped, "ok_count": ok_count,
                                              "mcp_url": mcp_url, "nav": "brains"}, auth=ctx)


@router.post("/brains/{slug}/delete", dependencies=[Depends(csrf_protect)])
def brain_delete(slug: str, request: Request, confirm: str = Form(""), ctx: Ctx = Depends(require_member("owner")), db: Session = Depends(get_db)):
    b = db.scalars(select(Brain).where(Brain.org_id == ctx.org.id, Brain.slug == slug)).first()
    if b is None:
        raise HTTPException(404, "No such brain.")
    if confirm != slug:
        return redirect(f"/app/brains/{slug}", "Type the brain's slug to confirm deletion.", "error")
    for v in db.scalars(select(BrainVersion).where(BrainVersion.brain_id == b.id)).all():
        db.delete(v)
    for p in db.scalars(select(MemoryProposal).where(MemoryProposal.brain_id == b.id)).all():
        db.delete(p)
    db.delete(b)
    db.commit()
    log_security(db, request, "brain_deleted", ctx.user, ctx.org.id, brain=slug)
    return redirect("/app/brains", f"Deleted {slug}.")


# --------------------------------------------------------------------------- memory


@router.get("/memory")
def memory(request: Request, q: str = "", brain: str = "", ctx: Ctx = Depends(require_member()), db: Session = Depends(get_db)):
    all_brains = _brains(db, ctx.org.id)
    chosen = next(((b, v) for b, v in all_brains if b.slug == brain), all_brains[0] if all_brains else (None, None))
    results, entries = [], []
    if chosen[1] is not None:
        root = snapshot_root(settings_of(request).data_dir, chosen[1].id, chosen[1].archive)
        store = MemoryStore(root)
        if q.strip():
            results = [h.memory for h in store.search(q, limit=20)]
        else:
            entries = sorted(store.memories(), key=lambda m: (m.kind, m.title))
    proposals = db.scalars(select(MemoryProposal).where(MemoryProposal.org_id == ctx.org.id, MemoryProposal.status == "pending").order_by(MemoryProposal.created_at.desc())).all()
    approved = db.scalars(select(MemoryProposal).where(MemoryProposal.org_id == ctx.org.id, MemoryProposal.status == "approved").order_by(MemoryProposal.reviewed_at.desc()).limit(20)).all()
    return render(request, "app/memory.html", {"brains": all_brains, "chosen": chosen[0], "q": q, "results": results, "entries": entries,
                                               "proposals": proposals, "approved": approved, "nav": "memory"}, auth=ctx)


@router.post("/memory/proposals/{pid}/{action}", dependencies=[Depends(csrf_protect)])
def review_proposal(pid: int, action: str, request: Request, ctx: Ctx = Depends(require_member("admin")), db: Session = Depends(get_db)):
    p = db.get(MemoryProposal, pid)
    if p is None or p.org_id != ctx.org.id or action not in ("approve", "reject") or p.status != "pending":
        raise HTTPException(404, "No such pending proposal.")
    p.status = "approved" if action == "approve" else "rejected"
    p.reviewed_by = ctx.user.email
    p.reviewed_at = utcnow()
    db.commit()
    log_security(db, request, f"memory_{p.status}", ctx.user, ctx.org.id, proposal=pid, title=p.title)
    return redirect("/app/memory", f"Memory proposal {p.status}.")


# --------------------------------------------------------------------------- audit


@router.get("/audit")
def audit(request: Request, harness: str = "", decision: str = "", days: int = 7, ctx: Ctx = Depends(require_member()), db: Session = Depends(get_db)):
    days = max(1, min(days, 90))
    since = utcnow() - dt.timedelta(days=days)
    base = [AuditEvent.org_id == ctx.org.id, AuditEvent.ts > since]
    if harness:
        base.append(AuditEvent.harness == harness)
    if decision:
        base.append(AuditEvent.decision == decision)
    rows = db.scalars(select(AuditEvent).where(*base).order_by(AuditEvent.ts.desc()).limit(200)).all()
    by_harness = db.execute(select(AuditEvent.harness, AuditEvent.decision, func.count(AuditEvent.id)).where(*base).group_by(AuditEvent.harness, AuditEvent.decision)).all()
    table: dict[str, dict[str, int]] = collections.defaultdict(lambda: {"allow": 0, "ask": 0, "deny": 0})
    for h, d, n in by_harness:
        table[h or "?"][d if d in ("allow", "ask", "deny") else "allow"] += n
    daily: dict[str, list[int]] = collections.OrderedDict()
    for i in range(days - 1, -1, -1):
        daily[(utcnow() - dt.timedelta(days=i)).date().isoformat()] = [0, 0]
    for ev in db.scalars(select(AuditEvent).where(*base).order_by(AuditEvent.ts.desc()).limit(20000)).all():
        k = ev.ts.date().isoformat()
        if k in daily:
            daily[k][0] += 1
            daily[k][1] += ev.decision in ("deny", "ask")
    peak = max([v[0] for v in daily.values()] or [1]) or 1
    harness_list = [h for (h,) in db.execute(select(AuditEvent.harness).where(AuditEvent.org_id == ctx.org.id).distinct()).all() if h]
    return render(request, "app/audit.html", {"rows": rows, "table": dict(table), "daily": daily, "peak": peak, "harness_filter": harness, "decision_filter": decision,
                                              "days": days, "harnesses": sorted(harness_list), "nav": "audit"}, auth=ctx)


# --------------------------------------------------------------------------- settings: members & invites


@router.get("/settings/members")
def members(request: Request, ctx: Ctx = Depends(require_member()), db: Session = Depends(get_db)):
    return _members_page(request, ctx, db)


def _members_page(request: Request, ctx: Ctx, db: Session, new_link: str | None = None, message: str | None = None):
    ms = db.execute(select(Membership, User).join(User, User.id == Membership.user_id).where(Membership.org_id == ctx.org.id).order_by(User.email)).all()
    invites = db.scalars(select(Invite).where(Invite.org_id == ctx.org.id, Invite.accepted_at.is_(None), Invite.expires_at > utcnow()).order_by(Invite.created_at.desc())).all()
    resp = render(request, "app/members.html", {"members": ms, "invites": invites, "roles": ROLES, "new_link": new_link, "message": message,
                                                "nav": "settings", "tab": "members"}, auth=ctx)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.post("/settings/invites", dependencies=[Depends(csrf_protect)])
def invite(request: Request, email: str = Form(""), role: str = Form("member"), ctx: Ctx = Depends(require_member("admin")), db: Session = Depends(get_db)):
    email = email.strip().lower()
    if not EMAIL_RE.match(email) or role not in ROLES:
        return redirect("/app/settings/members", "Enter a valid email and role.", "error")
    if role == "owner" and ctx.role != "owner":
        raise HTTPException(403, "Only owners can invite owners.")
    existing = db.execute(select(Membership).join(User, User.id == Membership.user_id).where(Membership.org_id == ctx.org.id, User.email == email)).first()
    if existing:
        return redirect("/app/settings/members", f"{email} is already a member.", "error")
    token = security.new_token()
    db.add(Invite(org_id=ctx.org.id, email=email, role=role, token_hash=security.digest(token), invited_by=ctx.user.id, expires_at=utcnow() + dt.timedelta(days=7)))
    db.commit()
    s = settings_of(request)
    link = f"{s.base_url}/invite/{token}"
    sent = mailer.send(s, email, f"Join {ctx.org.name}", f"{ctx.user.name or ctx.user.email} invited you to join {ctx.org.name} as {role}.\n\nAccept the invitation (valid 7 days):\n{link}")
    log_security(db, request, "member_invited", ctx.user, ctx.org.id, email=email, role=role)
    if sent:
        return redirect("/app/settings/members", f"Invitation emailed to {email}.")
    return _members_page(request, ctx, db, new_link=link, message=f"Invitation created for {email}. Email isn't configured, so copy this link and send it yourself.")


@router.post("/settings/invites/{iid}/revoke", dependencies=[Depends(csrf_protect)])
def revoke_invite(iid: int, request: Request, ctx: Ctx = Depends(require_member("admin")), db: Session = Depends(get_db)):
    inv = db.get(Invite, iid)
    if inv is None or inv.org_id != ctx.org.id:
        raise HTTPException(404, "No such invite.")
    db.delete(inv)
    db.commit()
    log_security(db, request, "invite_revoked", ctx.user, ctx.org.id, email=inv.email)
    return redirect("/app/settings/members", "Invitation revoked.")


def _owner_count(db: Session, org_id: int) -> int:
    return db.scalar(select(func.count(Membership.id)).where(Membership.org_id == org_id, Membership.role == "owner")) or 0


@router.post("/settings/members/{mid}/role", dependencies=[Depends(csrf_protect)])
def change_role(mid: int, request: Request, role: str = Form(...), ctx: Ctx = Depends(require_member("admin")), db: Session = Depends(get_db)):
    m = db.get(Membership, mid)
    if m is None or m.org_id != ctx.org.id or role not in ROLES:
        raise HTTPException(404, "No such member.")
    if (role == "owner" or m.role == "owner") and ctx.role != "owner":
        raise HTTPException(403, "Only owners can grant or remove the owner role.")
    if ROLE_RANK[m.role] > ROLE_RANK[ctx.role]:
        raise HTTPException(403, "You can't change someone with a higher role.")
    if m.role == "owner" and role != "owner" and _owner_count(db, ctx.org.id) <= 1:
        return redirect("/app/settings/members", "An organisation needs at least one owner.", "error")
    old = m.role
    m.role = role
    db.commit()
    log_security(db, request, "role_changed", ctx.user, ctx.org.id, member=m.user.email, old=old, new=role)
    return redirect("/app/settings/members", "Role updated.")


@router.post("/settings/members/{mid}/remove", dependencies=[Depends(csrf_protect)])
def remove_member(mid: int, request: Request, ctx: Ctx = Depends(require_member("admin")), db: Session = Depends(get_db)):
    m = db.get(Membership, mid)
    if m is None or m.org_id != ctx.org.id:
        raise HTTPException(404, "No such member.")
    if ROLE_RANK[m.role] > ROLE_RANK[ctx.role] or (m.role == "owner" and _owner_count(db, ctx.org.id) <= 1):
        return redirect("/app/settings/members", "You can't remove that member.", "error")
    email = m.user.email
    db.delete(m)
    db.commit()
    log_security(db, request, "member_removed", ctx.user, ctx.org.id, member=email)
    return redirect("/app/settings/members", f"Removed {email}.")


# --------------------------------------------------------------------------- settings: API tokens


@router.get("/settings/tokens")
def tokens(request: Request, ctx: Ctx = Depends(require_member("member")), db: Session = Depends(get_db)):
    return _tokens_page(request, ctx, db)


def _tokens_page(request: Request, ctx: Ctx, db: Session, new_token: str | None = None, status: int = 200):
    q = select(ApiToken).where(ApiToken.org_id == ctx.org.id).order_by(ApiToken.created_at.desc())
    if not ctx.can("admin"):
        q = q.where(ApiToken.user_id == ctx.user.id)
    resp = render(request, "app/tokens.html", {"tokens": db.scalars(q).all(), "scopes": SCOPES, "new_token": new_token, "now": utcnow(),
                                               "nav": "settings", "tab": "tokens"}, status=status, auth=ctx)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.post("/settings/tokens", dependencies=[Depends(csrf_protect)])
def create_token(request: Request, name: str = Form(""), scopes: list[str] = Form([]), expires_days: int = Form(90),
                 ctx: Ctx = Depends(require_member("member")), db: Session = Depends(get_db)):
    name = name.strip()[:100]
    scopes = [s for s in scopes if s in SCOPES]
    days = expires_days if expires_days in (0, 30, 90, 365) else 90
    if not name or not scopes:
        return redirect("/app/settings/tokens", "Give the token a name and at least one scope.", "error")
    if "publish" in scopes and not ctx.can("admin"):
        raise HTTPException(403, "Only admins can create publish tokens.")
    token = security.new_token("ebk_")
    db.add(ApiToken(org_id=ctx.org.id, user_id=ctx.user.id, name=name, prefix=token[:10], token_hash=security.digest(token), scopes=scopes,
                    expires_at=utcnow() + dt.timedelta(days=days) if days > 0 else None))
    db.commit()
    log_security(db, request, "token_created", ctx.user, ctx.org.id, name=name, scopes=scopes, expires_days=days)
    # Shown exactly once, in this response; only its SHA-256 is stored.
    return _tokens_page(request, ctx, db, new_token=token, status=201)


@router.post("/settings/tokens/{tid}/revoke", dependencies=[Depends(csrf_protect)])
def revoke_token(tid: int, request: Request, ctx: Ctx = Depends(require_member("member")), db: Session = Depends(get_db)):
    tok = db.get(ApiToken, tid)
    if tok is None or tok.org_id != ctx.org.id or (tok.user_id != ctx.user.id and not ctx.can("admin")):
        raise HTTPException(404, "No such token.")
    tok.revoked_at = utcnow()
    db.commit()
    log_security(db, request, "token_revoked", ctx.user, ctx.org.id, name=tok.name)
    return redirect("/app/settings/tokens", f"Revoked {tok.name}.")


# --------------------------------------------------------------------------- settings: organisation & security log


@router.get("/settings/organization")
def org_settings(request: Request, ctx: Ctx = Depends(require_member("admin"))):
    return render(request, "app/org_settings.html", {"nav": "settings", "tab": "organization"}, auth=ctx)


@router.post("/settings/organization", dependencies=[Depends(csrf_protect)])
def org_update(request: Request, name: str = Form(""), require_2fa: str = Form(""), ctx: Ctx = Depends(require_member("admin")), db: Session = Depends(get_db)):
    org = db.get(Organization, ctx.org.id)
    want = require_2fa == "on"
    if want != org.require_2fa and ctx.role != "owner":
        raise HTTPException(403, "Only owners can change the two-factor requirement.")
    if want and not ctx.user.totp_enabled:
        return redirect("/app/settings/organization", "Turn on two-factor authentication for your own account first.", "error")
    if name.strip():
        org.name = name.strip()[:200]
    changed = want != org.require_2fa
    org.require_2fa = want
    db.commit()
    log_security(db, request, "org_updated", ctx.user, org.id, name=org.name, require_2fa=want if changed else None)
    return redirect("/app/settings/organization", "Organisation updated.")


@router.get("/settings/security-log")
def security_log(request: Request, ctx: Ctx = Depends(require_member("admin")), db: Session = Depends(get_db)):
    member_ids = [m.user_id for m in db.scalars(select(Membership).where(Membership.org_id == ctx.org.id)).all()]
    rows = db.scalars(select(SecurityEvent).where((SecurityEvent.org_id == ctx.org.id) | (SecurityEvent.org_id.is_(None) & SecurityEvent.user_id.in_(member_ids)))
                      .order_by(SecurityEvent.created_at.desc()).limit(300)).all()
    return render(request, "app/security_log.html", {"rows": rows, "nav": "settings", "tab": "security"}, auth=ctx)
