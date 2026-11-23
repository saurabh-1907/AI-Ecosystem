"""Compile a Brain into every target harness's native files.

Pipeline: targets emit files (with a digest placeholder in hook commands) ->
identical paths shared by several targets are de-duplicated (conflicts are
errors) -> the runtime bundle (policy + hooks + session context + generated
paths) is serialised -> its digest is substituted into every native hook
command so the harness re-prompts for trust whenever policy changes and the
runtime can detect tampering.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .model import Brain
from .runtime.brain_hook import bundle_digest
from .targets import get
from .targets.base import RUNTIME_SCRIPT, SHA_PLACEHOLDER, Context, OutputFile, ReportRow

BUNDLE = ".brain/runtime/bundle.json"
LOCK = ".brain/brain.lock.json"
RUNTIME_SRC = Path(__file__).parent / "runtime" / "brain_hook.py"


@dataclass
class CompileResult:
    files: dict[str, OutputFile]
    owners: dict[str, list[str]]
    rows: list[ReportRow]
    digest: str
    errors: list[str] = field(default_factory=list)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def session_context(brain: Brain) -> str:
    lines = [f"[Enterprise Brain: {brain.name}] This workspace is governed by a portable enterprise brain; the same rules apply in every agent harness."]
    if brain.skills:
        lines.append("Skills: " + "; ".join(f"{s.name} - {s.description[:90]}" for s in brain.skills.values()))
    if brain.runtime.register_mcp:
        lines.append("Organisational memory: call the `brain` MCP tools `memory_search` before decisions and `memory_write` to record new decisions, facts or lessons.")
    pinned = [m for m in brain.memories if m.pin and m.status == "active"]
    if pinned:
        lines.append("Pinned knowledge:")
        for m in pinned:
            body = " ".join(m.body.split())
            lines.append(f"- {m.title}: {body[:400]}")
    text = "\n".join(lines)
    return text[:6000]


def _policy_dict(brain: Brain) -> dict:
    p = brain.policy
    rules = lambda rs: [{"pattern": r.pattern, "reason": r.reason, "locked": r.locked} for r in rs]  # noqa: E731
    return {
        "fail_closed": p.fail_closed,
        "shell_deny": rules(p.shell_deny),
        "shell_ask": rules(p.shell_ask),
        "protected_paths": p.protected_paths,
        "readonly_paths": p.readonly_paths,
        "protect_generated": p.protect_generated,
        "scan_prompts_for_secrets": p.scan_prompts_for_secrets,
        "secret_patterns": rules(p.secret_patterns),
        "mcp_allow": p.mcp_allow,
    }


def build(brain: Brain, targets: list[str] | None = None) -> CompileResult:
    ctx = Context(brain)
    files: dict[str, OutputFile] = {}
    owners: dict[str, list[str]] = {}
    errors: list[str] = [str(d) for d in brain.errors]
    for name in targets or brain.targets:
        for f in get(name).compile(ctx):
            if f.path in files and files[f.path].content != f.content:
                errors.append(f"conflict: {f.path} differs between targets {owners[f.path]} and {name}")
                continue
            files.setdefault(f.path, f)
            owners.setdefault(f.path, [])
            if name not in owners[f.path]:
                owners[f.path].append(name)

    generated = sorted({*files, RUNTIME_SCRIPT, BUNDLE})
    bundle = {
        "brain": brain.name,
        "generator": f"enterprise-brain {__version__}",
        "audit_dir": brain.runtime.audit_dir,
        "policy": _policy_dict(brain),
        "hooks": [
            {
                "name": h.name, "events": h.events, "run": h.run, "tools": h.tools,
                "timeout": h.timeout, "compat": h.compat, "targets": h.targets, "origin": h.origin,
            }
            for h in brain.hooks
        ],
        "generated": [g for g in generated if not g.startswith(".brain/runtime/gateway/")] + [LOCK],
        "context": session_context(brain),
    }
    bundle_bytes = (json.dumps(bundle, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    script_bytes = RUNTIME_SRC.read_bytes()
    digest = bundle_digest(bundle_bytes, script_bytes)
    placeholder = SHA_PLACEHOLDER.encode()
    for f in files.values():
        if placeholder in f.content:
            f.content = f.content.replace(placeholder, digest.encode())
    files[RUNTIME_SCRIPT] = OutputFile(RUNTIME_SCRIPT, script_bytes, "runtime", executable=True)
    files[BUNDLE] = OutputFile(BUNDLE, bundle_bytes, "runtime")
    owners[RUNTIME_SCRIPT] = owners[BUNDLE] = ["runtime"]
    return CompileResult(files=dict(sorted(files.items())), owners=owners, rows=ctx.rows, digest=digest, errors=errors)


# --------------------------------------------------------------------------- write / check


def read_lock(root: Path) -> dict:
    p = root / LOCK
    if not p.is_file():
        return {"files": {}}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {"files": {}}


def lock_for(result: CompileResult) -> dict:
    return {
        "generator": f"enterprise-brain {__version__}",
        "digest": result.digest,
        "files": {p: {"sha256": _sha(f.content), "targets": result.owners.get(p, [])} for p, f in result.files.items()},
    }


@dataclass
class WriteReport:
    written: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)


def write(root: Path, result: CompileResult, force: bool = False, dry_run: bool = False) -> WriteReport:
    rep = WriteReport()
    old = read_lock(root).get("files", {})
    for path, f in result.files.items():
        dest = root / path
        if dest.exists():
            current = dest.read_bytes()
            if current == f.content:
                rep.unchanged.append(path)
                continue
            if path not in old:
                if not force:
                    rep.conflicts.append(f"{path}: exists and is not managed by brain (run `brain import` first, or --force to overwrite)")
                    continue
            elif _sha(current) != old[path]["sha256"] and not force:
                rep.conflicts.append(f"{path}: was hand-edited since the last compile (move the change into .brain/, or --force)")
                continue
        rep.written.append(path)
    if rep.conflicts:
        return rep
    for path in list(old):
        if path not in result.files:
            dest = root / path
            if dest.is_file() and _sha(dest.read_bytes()) == old[path]["sha256"]:
                rep.removed.append(path)
    if dry_run:
        return rep
    for path in rep.written:
        f = result.files[path]
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(f.content)
        if f.executable:
            dest.chmod(dest.stat().st_mode | 0o111)
    for path in rep.removed:
        (root / path).unlink()
        parent = (root / path).parent
        while parent != root and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
    (root / LOCK).write_text(json.dumps(lock_for(result), indent=2) + "\n", encoding="utf-8")
    return rep


def check(root: Path, result: CompileResult) -> list[str]:
    """Return drift messages; empty means the repo matches .brain/ exactly."""
    problems: list[str] = []
    for path, f in result.files.items():
        dest = root / path
        if not dest.is_file():
            problems.append(f"missing: {path}")
        elif dest.read_bytes() != f.content:
            problems.append(f"out of date or hand-edited: {path}")
        elif f.executable and os.name != "nt" and not os.access(dest, os.X_OK):
            problems.append(f"not executable: {path}")
    lock = read_lock(root)
    for path in lock.get("files", {}):
        if path not in result.files and (root / path).exists():
            problems.append(f"orphaned generated file: {path}")
    if lock.get("digest") != result.digest:
        problems.append(f"lock digest mismatch: {LOCK} is stale")
    return problems
