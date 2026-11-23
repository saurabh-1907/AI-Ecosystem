"""Machine API (bearer API tokens): publish brains, ingest audit events, sync memory."""

from __future__ import annotations

import datetime as dt
import json
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import AuditEvent, Brain, BrainVersion, MemoryProposal, utcnow
from ..storage import UploadError, validate_upload
from ..web import api_token, enforce_rate, get_db, settings_of

router = APIRouter(prefix="/api/v1")
SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
AUDIT_FIELDS = {
    "harness": 32, "event": 32, "tool": 200, "tool_kind": 32, "decision": 16, "reason": 2000,
    "decided_by": 100, "user": 200, "session_id": 200, "model": 200, "command": 2000, "brain": 64,
}


@router.get("/me")
def me(request: Request, db: Session = Depends(get_db)):
    tok = api_token(request, db, None)
    return {"organization": tok.org.slug, "token": tok.name, "scopes": tok.scopes,
            "expires_at": tok.expires_at.isoformat() if tok.expires_at else None}


@router.post("/brains/{slug}/versions")
async def publish(slug: str, request: Request):
    data = await request.body()  # await I/O first; DB work happens in the threadpool
    return await run_in_threadpool(_with_db, request, _publish, slug, data)


def _with_db(request: Request, fn, *args):
    db = request.app.state.SessionLocal()
    try:
        return fn(request, db, *args)
    finally:
        db.close()


def _publish(request: Request, db: Session, slug: str, data: bytes):
    tok = api_token(request, db, "publish")
    enforce_rate(db, f"publish:{tok.id}", 60, 3600)
    if not SLUG_RE.match(slug) or len(slug) > 64:
        raise HTTPException(400, "brain slug must be lowercase letters, digits and single hyphens")
    s = settings_of(request)
    try:
        brain, summary, report, digest = validate_upload(data, s.max_upload_mb * 1024 * 1024)
    except UploadError as exc:
        return JSONResponse({"error": str(exc), "details": exc.details}, status_code=422)
    try:
        source = json.loads(request.headers.get("x-brain-source") or "{}")
        source = {str(k)[:40]: str(v)[:200] for k, v in source.items()} if isinstance(source, dict) else {}
    except ValueError:
        source = {}
    row = db.scalars(select(Brain).where(Brain.org_id == tok.org_id, Brain.slug == slug)).first()
    if row is None:
        row = Brain(org_id=tok.org_id, slug=slug, name=summary["name"][:200], description=summary["description"])
        db.add(row)
        db.flush()
    else:
        row.name, row.description = summary["name"][:200], summary["description"]
    latest = db.get(BrainVersion, row.latest_version_id) if row.latest_version_id else None
    if latest and latest.digest == digest:
        db.commit()
        return {"brain": slug, "version": latest.number, "digest": digest, "unchanged": True, "url": f"{s.base_url}/app/brains/{slug}"}
    number = (db.scalar(select(func.max(BrainVersion.number)).where(BrainVersion.brain_id == row.id)) or 0) + 1
    v = BrainVersion(brain_id=row.id, number=number, digest=digest, archive=data, size=len(data), summary=summary, report=report,
                     source=source, uploaded_by=f"token:{tok.name}")
    db.add(v)
    db.flush()
    row.latest_version_id = v.id
    db.commit()
    return JSONResponse({"brain": slug, "version": number, "digest": digest, "unchanged": False, "url": f"{s.base_url}/app/brains/{slug}"}, status_code=201)


def _ts(value) -> dt.datetime:
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return t.astimezone(dt.timezone.utc).replace(tzinfo=None) if t.tzinfo else t
    except ValueError:
        return utcnow()


@router.post("/audit")
async def ingest_audit(request: Request):
    """Target for BRAIN_AUDIT_URL: the hook runtime ships batches of decision records."""
    body = await request.body()
    return await run_in_threadpool(_with_db, request, _ingest, body)


def _ingest(request: Request, db: Session, body: bytes):
    tok = api_token(request, db, "audit")
    enforce_rate(db, f"audit:{tok.id}", 1200, 60)
    if len(body) > 2 * 1024 * 1024:
        raise HTTPException(413, "payload too large")
    try:
        payload = json.loads(body or b"null")
    except ValueError:
        raise HTTPException(400, "invalid JSON")
    records = payload if isinstance(payload, list) else [payload]
    if not records or len(records) > 500 or not all(isinstance(r, dict) for r in records):
        raise HTTPException(400, "send one record object or a list of up to 500")
    now = utcnow()
    for r in records:
        vals = {k: str(r.get(k) or "")[:n] for k, n in AUDIT_FIELDS.items()}
        paths = r.get("paths") if isinstance(r.get("paths"), list) else []
        db.add(AuditEvent(
            org_id=tok.org_id, ts=min(_ts(r.get("ts")), now + dt.timedelta(minutes=5)), brain=vals["brain"], harness=vals["harness"],
            event=vals["event"], tool=vals["tool"], tool_kind=vals["tool_kind"], decision=vals["decision"], reason=vals["reason"],
            decided_by=vals["decided_by"], actor=vals["user"], session_id=vals["session_id"], model=vals["model"],
            command=vals["command"], paths=[str(p)[:300] for p in paths[:50]],
        ))
    db.commit()
    return JSONResponse({"accepted": len(records)}, status_code=202)


@router.get("/brains/{slug}/memory-proposals")
def list_proposals(slug: str, request: Request, status: str = "approved", db: Session = Depends(get_db)):
    tok = api_token(request, db, "memory")
    brain = db.scalars(select(Brain).where(Brain.org_id == tok.org_id, Brain.slug == slug)).first()
    if brain is None:
        raise HTTPException(404, "unknown brain")
    rows = db.scalars(select(MemoryProposal).where(MemoryProposal.brain_id == brain.id, MemoryProposal.status == status).order_by(MemoryProposal.id)).all()
    return {"proposals": [{"id": p.id, "title": p.title, "kind": p.kind, "content": p.content, "tags": p.tags, "proposed_by": p.proposed_by,
                           "reviewed_by": p.reviewed_by, "created_at": p.created_at.isoformat()} for p in rows]}


@router.post("/memory-proposals/{pid}/exported")
def mark_exported(pid: int, request: Request, db: Session = Depends(get_db)):
    tok = api_token(request, db, "memory")
    p = db.get(MemoryProposal, pid)
    if p is None or p.org_id != tok.org_id:
        raise HTTPException(404, "unknown proposal")
    if p.status != "approved":
        raise HTTPException(409, "only approved proposals can be exported")
    p.status = "exported"
    db.commit()
    return {"id": pid, "status": "exported"}
