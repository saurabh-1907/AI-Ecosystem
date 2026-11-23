"""Hosted brain MCP endpoint: POST /mcp/<org>/<brain> (streamable HTTP, JSON responses).

Every harness can point at one URL with a bearer token. Memory writes from
agents become *proposals* that an admin approves in the dashboard; approved
memory is searchable immediately and can be pulled into git with
``brain memory pull``.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from sqlalchemy import or_, select
from brain.mcp_server import BrainServer, _text
from brain.memory import KINDS

from ..models import Brain, BrainVersion, MemoryProposal
from ..storage import snapshot_root
from ..web import api_token, enforce_rate, settings_of

router = APIRouter()
_servers_lock = threading.Lock()


class HostedBrainServer(BrainServer):
    def __init__(self, root: Path, sessionmaker, org_id: int, brain_id: int):
        super().__init__(root, readonly=False)
        self.sessionmaker, self.org_id, self.brain_id = sessionmaker, org_id, brain_id
        self.actor = ""
        self.call_lock = threading.Lock()

    def tool_memory_write(self, args: dict) -> dict:
        title, content = str(args.get("title", "")).strip(), str(args.get("content", "")).strip()
        kind = str(args.get("kind", "fact"))
        if not title or not content or kind not in KINDS:
            raise ValueError(f"title and content are required; kind must be one of {KINDS}")
        db = self.sessionmaker()
        try:
            p = MemoryProposal(org_id=self.org_id, brain_id=self.brain_id, title=title[:300], kind=kind, content=content[:20000],
                               tags=[str(t)[:50] for t in (args.get("tags") or [])][:20], proposed_by=self.actor)
            db.add(p)
            db.commit()
            pid = p.id
        finally:
            db.close()
        return _text(f"Proposed memory #{pid} '{title}'. An admin reviews it in the Enterprise Brain dashboard; once approved it is searchable by every agent.",
                     structured={"proposal_id": pid, "status": "pending"})

    def tool_memory_search(self, args: dict) -> dict:
        result = super().tool_memory_search(args)
        terms = [t for t in str(args.get("query") or "").lower().split() if len(t) > 2][:8]
        if not terms:
            return result
        db = self.sessionmaker()
        try:
            conds = [or_(MemoryProposal.title.ilike(f"%{t}%"), MemoryProposal.content.ilike(f"%{t}%")) for t in terms]
            rows = db.scalars(select(MemoryProposal).where(MemoryProposal.brain_id == self.brain_id, MemoryProposal.status.in_(("approved", "exported")), or_(*conds)).limit(5)).all()
        finally:
            db.close()
        if not rows:
            return result
        extra = "\n\n---\n\n".join(f"## {p.title}\nkind: {p.kind} | approved memory (not yet in git)\n\n{p.content[:1500]}" for p in rows)
        text = result["content"][0]["text"]
        result["content"][0]["text"] = extra if text.startswith("No organisational memory") else text + "\n\n---\n\n" + extra
        sc = result.get("structuredContent") or {"results": []}
        sc["results"] = list(sc.get("results", [])) + [{"title": p.title, "kind": p.kind, "path": f"proposal:{p.id}", "origin": "dashboard"} for p in rows]
        result["structuredContent"] = sc
        return result


def _server(request: Request, version: BrainVersion, org_id: int) -> HostedBrainServer:
    with _servers_lock:
        _servers = request.app.state.mcp_servers  # per app instance (and its database)
        srv = _servers.get(version.id)
        if srv is None:
            root = snapshot_root(settings_of(request).data_dir, version.id, version.archive)
            srv = HostedBrainServer(root, request.app.state.SessionLocal, org_id, version.brain_id)
            _servers[version.id] = srv
            for old in list(_servers)[:-64]:  # bound the cache
                _servers.pop(old, None)
        return srv


@router.get("/mcp/{org}/{brain}")
def mcp_get(org: str, brain: str):
    return Response(status_code=405, headers={"Allow": "POST"})


@router.post("/mcp/{org}/{brain}")
async def mcp_post(org: str, brain: str, request: Request):
    origin = request.headers.get("origin")
    if origin:
        o, b = urlparse(origin), urlparse(settings_of(request).base_url)
        if (o.scheme, o.netloc) != (b.scheme, b.netloc):
            raise HTTPException(403, "origin not allowed")
    body = await request.body()  # await I/O first; no DB connection is held across awaits
    return await run_in_threadpool(_mcp_sync, request, org, brain, body)


def _mcp_sync(request: Request, org: str, brain: str, body: bytes):
    db = request.app.state.SessionLocal()
    try:
        tok = api_token(request, db, "mcp")
        enforce_rate(db, f"mcp:{tok.id}", 600, 60)
        if tok.org.slug != org:
            raise HTTPException(404, "unknown brain")
        row = db.scalars(select(Brain).where(Brain.org_id == tok.org_id, Brain.slug == brain)).first()
        if row is None or not row.latest_version_id:
            raise HTTPException(404, "unknown brain (publish it first with `brain publish`)")
        version = db.get(BrainVersion, row.latest_version_id)
        token_name, org_id = tok.name, tok.org_id
    finally:
        db.close()  # release the connection before the (possibly slower) MCP call
    try:
        msg = json.loads(body or b"null")
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}, status_code=400)
    srv = _server(request, version, org_id)
    with srv.call_lock:
        srv.actor = f"token:{token_name}"
        if isinstance(msg, list):
            replies = [r for r in (srv.handle(m) for m in msg) if r is not None]
            return JSONResponse(replies) if replies else Response(status_code=202)
        reply = srv.handle(msg)
    return JSONResponse(reply) if reply is not None else Response(status_code=202)
