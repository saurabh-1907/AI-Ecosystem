"""The Enterprise Brain MCP server (stdio and streamable HTTP, stdlib only).

MCP is the one integration surface every major harness and most open-source
agent runners share, so the brain's *live* capabilities are served here:

* ``memory_search`` / ``memory_write`` - organisational memory
* ``skills_list`` / ``skill_get``     - the skill catalogue, for runners without native skills
* ``policy_check``                    - ask the policy engine before acting
* ``instructions_get``                - compiled instructions for runners that don't read AGENTS.md
* MCP *prompts* for every user-invocable skill, which harnesses surface as slash commands.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from . import __version__, compiler, loader
from .memory import KINDS, MemoryStore
from .runtime import brain_hook
from .targets.base import agents_md, overlay

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _text(text: str, is_error: bool = False, structured: Any = None) -> dict:
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if structured is not None:
        out["structuredContent"] = structured
    return out


TOOLS = [
    {
        "name": "memory_search",
        "title": "Search organisational memory",
        "description": "Search the enterprise brain's durable memory (decisions, facts, runbooks, lessons, glossary). Call this before making architectural or process decisions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What you want to know"},
                "kind": {"type": "string", "enum": list(KINDS)},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "memory_write",
        "title": "Record organisational memory",
        "description": "Record a durable decision, fact, runbook, lesson or glossary entry as a reviewable Markdown file under .brain/memory/. Use for knowledge future agents and humans must not lose.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "content": {"type": "string", "description": "Markdown body: context, the decision/fact, and why"},
                "kind": {"type": "string", "enum": list(KINDS), "default": "fact"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "supersedes": {"type": "string", "description": "slug of a memory this replaces"},
            },
            "required": ["title", "content"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "skills_list",
        "title": "List skills",
        "description": "List the organisation's skills (reusable, task-specific instructions).",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "skill_get",
        "title": "Load a skill",
        "description": "Load a skill's full instructions, or one of its support files.",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "file": {"type": "string", "description": "optional support file path inside the skill"}},
            "required": ["name"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "policy_check",
        "title": "Check policy",
        "description": "Ask the enterprise policy engine whether a shell command or file access is allowed before attempting it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "path": {"type": "string"},
                "action": {"type": "string", "enum": ["read", "edit"], "default": "edit"},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "instructions_get",
        "title": "Get instructions",
        "description": "Return the organisation's compiled agent instructions (AGENTS.md), optionally with a harness-specific overlay.",
        "inputSchema": {"type": "object", "properties": {"target": {"type": "string"}}},
        "annotations": {"readOnlyHint": True},
    },
]


class BrainServer:
    def __init__(self, root: Path, readonly: bool = False):
        self.root = Path(root)
        self.readonly = readonly or os.environ.get("BRAIN_MEMORY_READONLY") == "1"
        self.store = MemoryStore(self.root)
        self._lock = threading.Lock()

    def brain(self):
        return loader.load(self.root)

    # ------------------------------------------------------------ dispatch
    def handle(self, msg: dict) -> dict | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
        method, mid = msg.get("method"), msg.get("id")
        is_notification = "id" not in msg
        if method is None:  # a response from the client; ignore
            return None
        try:
            fn: Callable | None = getattr(self, "rpc_" + method.replace("/", "_"), None)
            if fn is None:
                if is_notification:
                    return None
                raise RpcError(-32601, f"method not found: {method}")
            with self._lock:
                result = fn(msg.get("params") or {})
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        except RpcError as exc:
            return None if is_notification else {"jsonrpc": "2.0", "id": mid, "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:  # noqa: BLE001
            return None if is_notification else {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"internal error: {exc}"}}

    # ------------------------------------------------------------ lifecycle
    def rpc_initialize(self, params: dict) -> dict:
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        b = self.brain()
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}, "prompts": {"listChanged": False}},
            "serverInfo": {"name": "enterprise-brain", "title": f"Enterprise Brain ({b.name})", "version": __version__},
            "instructions": compiler.session_context(b),
        }

    def rpc_notifications_initialized(self, params: dict) -> None:
        return None

    def rpc_ping(self, params: dict) -> dict:
        return {}

    # ------------------------------------------------------------ tools
    def rpc_tools_list(self, params: dict) -> dict:
        tools = [t for t in TOOLS if not (self.readonly and t["name"] == "memory_write")]
        return {"tools": tools}

    def rpc_tools_call(self, params: dict) -> dict:
        name = params.get("name")
        args = params.get("arguments") or {}
        fn = getattr(self, "tool_" + str(name), None)
        if fn is None or (self.readonly and name == "memory_write"):
            raise RpcError(-32602, f"unknown tool: {name}")
        try:
            return fn(args)
        except (ValueError, KeyError, FileNotFoundError) as exc:
            return _text(f"error: {exc}", is_error=True)

    def tool_memory_search(self, args: dict) -> dict:
        query = str(args.get("query") or "")
        limit = max(1, min(int(args.get("limit", 5)), 20))
        hits = self.store.search(query, limit=limit, kind=args.get("kind"))
        if not hits:
            return _text(f"No organisational memory matches '{query}'.", structured={"results": []})
        parts, results = [], []
        for h in hits:
            m = h.memory
            body = m.body if len(m.body) <= 1500 else m.body[:1500] + " ..."
            parts.append(f"## {m.title}\nkind: {m.kind} | tags: {', '.join(m.tags) or '-'} | source: {m.path} ({m.origin})\n\n{body}")
            results.append({"title": m.title, "kind": m.kind, "tags": m.tags, "path": m.path, "origin": m.origin, "score": round(h.score, 3)})
        return _text("\n\n---\n\n".join(parts), structured={"results": results})

    def tool_memory_write(self, args: dict) -> dict:
        path = self.store.write(
            title=str(args.get("title", "")),
            content=str(args.get("content", "")),
            kind=str(args.get("kind", "fact")),
            tags=[str(t) for t in args.get("tags") or []],
            author=os.environ.get("BRAIN_USER") or os.environ.get("USER"),
            supersedes=args.get("supersedes"),
        )
        rel = path.relative_to(self.root).as_posix()
        return _text(f"Recorded {rel}. Commit it through a pull request so the team can review it.", structured={"path": rel})

    def tool_skills_list(self, args: dict) -> dict:
        b = self.brain()
        rows = [{"name": s.name, "description": s.description, "invocation": s.invocation, "origin": s.origin} for s in b.skills.values()]
        text = "\n".join(f"- {r['name']}: {r['description']}" for r in rows) or "No skills defined."
        return _text(text, structured={"skills": rows})

    def tool_skill_get(self, args: dict) -> dict:
        b = self.brain()
        skill = b.skills.get(str(args.get("name")))
        if skill is None:
            raise KeyError(f"no skill named {args.get('name')!r}")
        file = args.get("file")
        if file:
            if file not in skill.files:
                raise FileNotFoundError(f"{file} is not a file of skill {skill.name} (files: {skill.files})")
            return _text((Path(skill.source_dir) / file).read_text(encoding="utf-8", errors="replace"))
        extra = f"\n\nSupport files (load with skill_get file=...): {', '.join(skill.files)}" if skill.files else ""
        return _text(f"# Skill: {skill.name}\n{skill.description}\n\n{skill.body}{extra}")

    def tool_policy_check(self, args: dict) -> dict:
        b = self.brain()
        result = compiler.build(b)
        bundle = json.loads(result.files[compiler.BUNDLE].content)
        command, path = args.get("command"), args.get("path")
        if not command and not path:
            raise ValueError("provide a command or a path")
        if command:
            tool = {"name": "Bash", "kind": "shell", "mcp_server": None, "input": {"command": command}, "command": command, "paths": []}
        else:
            kind = "read" if args.get("action") == "read" else "edit"
            tool = {"name": kind, "kind": kind, "mcp_server": None, "input": {"file_path": path}, "command": None, "paths": [brain_hook.rel_path(path, str(self.root), str(self.root))]}
        ev = {"event": "pre_tool", "tool": tool, "root": str(self.root), "cwd": str(self.root)}
        d = brain_hook.evaluate_policy(ev, bundle["policy"], bundle["generated"])
        text = f"{d['decision'].upper()}" + (f": {d['reason']}" if d["reason"] else "")
        return _text(text, structured={"decision": d["decision"], "reason": d["reason"]})

    def tool_instructions_get(self, args: dict) -> dict:
        b = self.brain()
        text = agents_md(b)
        target = args.get("target")
        if target:
            extra = overlay(b, str(target))
            if extra:
                text += "\n" + extra + "\n"
        return _text(text)

    # ------------------------------------------------------------ prompts
    def rpc_prompts_list(self, params: dict) -> dict:
        b = self.brain()
        prompts = []
        for s in b.skills.values():
            if s.invocation in ("user", "both"):
                prompts.append({
                    "name": s.name,
                    "description": s.description,
                    "arguments": [{"name": "args", "description": s.argument_hint or "what to work on", "required": False}],
                })
        return {"prompts": prompts}

    def rpc_prompts_get(self, params: dict) -> dict:
        b = self.brain()
        skill = b.skills.get(str(params.get("name")))
        if skill is None or skill.invocation == "model":
            raise RpcError(-32602, f"unknown prompt: {params.get('name')}")
        args = (params.get("arguments") or {}).get("args", "")
        text = f"Follow the '{skill.name}' skill below.\n\n{skill.body}"
        if args:
            text += f"\n\n## Request\n{args}"
        return {"description": skill.description, "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}


# --------------------------------------------------------------------------- transports


def serve_stdio(server: BrainServer, stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply: Any = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            if isinstance(msg, list):
                reply = [r for r in (server.handle(m) for m in msg) if r is not None] or None
            else:
                reply = server.handle(msg)
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()


def make_http_handler(server: BrainServer, token: str | None, allowed_origins: list[str]):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet by default
            if os.environ.get("BRAIN_MCP_LOG"):
                super().log_message(fmt, *args)

        def _send(self, code: int, body: Any = None, ctype: str = "application/json"):
            data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
            self.send_response(code)
            if data:
                self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _authorised(self) -> bool:
            origin = self.headers.get("Origin")
            if origin and origin not in allowed_origins:
                self._send(403, {"error": "origin not allowed"})
                return False
            if token and self.headers.get("Authorization") != f"Bearer {token}":
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Bearer realm="enterprise-brain"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
            return True

        def do_GET(self):
            if self.path == "/healthz":
                return self._send(200, {"status": "ok", "version": __version__})
            if not self._authorised():
                return
            self._send(405, {"error": "this server does not offer an SSE stream; POST JSON-RPC to /mcp"})

        def do_DELETE(self):
            self._send(405)

        def do_POST(self):
            if self.path.rstrip("/") != "/mcp":
                return self._send(404, {"error": "not found"})
            if not self._authorised():
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                msg = json.loads(self.rfile.read(length) or b"null")
            except ValueError:
                return self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            if isinstance(msg, list):
                replies = [r for r in (server.handle(m) for m in msg) if r is not None]
                return self._send(200, replies) if replies else self._send(202)
            reply = server.handle(msg)
            if reply is None:
                return self._send(202)
            self._send(200, reply)

    return Handler


def serve_http(server: BrainServer, host: str, port: int) -> ThreadingHTTPServer:
    token = os.environ.get("BRAIN_MCP_TOKEN")
    origins = [o for o in os.environ.get("BRAIN_MCP_ALLOWED_ORIGINS", "").split(",") if o]
    if host not in ("127.0.0.1", "localhost", "::1") and not token:
        raise SystemExit("refusing to listen on a non-loopback address without BRAIN_MCP_TOKEN")
    return ThreadingHTTPServer((host, port), make_http_handler(server, token, origins))
