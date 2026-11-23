"""Export a resolved brain (with everything it ``extends``) as one flat ``.brain/``.

Used by ``brain export`` and ``brain publish``: the hosted service receives a
self-contained snapshot, so it never needs access to the organisation brain's
repository. Locked org rules stay locked.
"""

from __future__ import annotations

import io
import shutil
import tarfile
from pathlib import Path
from typing import Any

from . import frontmatter
from .frontmatter import dump_yaml
from .model import Brain

SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")


def _rules(rules) -> list[dict[str, Any]]:
    return [{"pattern": r.pattern, "reason": r.reason, **({"locked": True} if r.locked else {})} for r in rules]


def export_flat(brain: Brain, dest: Path) -> Path:
    out = Path(dest) / ".brain"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    manifest: dict[str, Any] = {
        "version": 1,
        "name": brain.name,
        "description": brain.description,
        "targets": brain.targets,
        "runtime": {
            "python": brain.runtime.python,
            "brain_command": brain.runtime.brain_command,
            "register_mcp": brain.runtime.register_mcp,
            "audit_dir": brain.runtime.audit_dir,
        },
        "models": {
            **({"default": brain.default_profile} if brain.default_profile else {}),
            "profiles": {p.name: {**({"description": p.description} if p.description else {}), **p.per_target} for p in brain.profiles.values()},
        },
    }
    if brain.extends:
        manifest["flattened_from"] = brain.extends
    (out / "brain.yaml").write_text(dump_yaml(manifest), encoding="utf-8")

    (out / "instructions").mkdir()
    for i, ins in enumerate(brain.instructions):
        meta = {"targets": ins.targets} if ins.targets else {}
        name = f"{i:03d}-{ins.origin if ins.origin != 'local' else 'repo'}-{ins.name}.md"
        (out / "instructions" / name).write_text(frontmatter.render(meta, ins.body), encoding="utf-8")

    for skill in brain.skills.values():
        sdir = out / "skills" / skill.name
        shutil.copytree(skill.source_dir, sdir, ignore=SKIP)
        meta: dict[str, Any] = {"name": skill.name, "description": skill.description, "license": skill.license, "compatibility": skill.compatibility,
                                "metadata": skill.metadata or None, "allowed-tools": skill.allowed_tools or None,
                                "invocation": None if skill.invocation == "both" else skill.invocation, "argument-hint": skill.argument_hint}
        (sdir / "SKILL.md").write_text(frontmatter.render(meta, skill.body), encoding="utf-8")

    if brain.agents:
        (out / "agents").mkdir()
    for agent in brain.agents.values():
        meta = {"name": agent.name, "description": agent.description}
        if agent.model not in ("inherit", ""):
            meta["model"] = agent.model
        if agent.tools is not None:
            meta["tools"] = list(agent.tools)  # [] (no tools) must survive, so no empty-dropping here
        for key, value in (("skills", agent.skills), ("max_turns", agent.max_turns), ("temperature", agent.temperature)):
            if value not in (None, [], ""):
                meta[key] = value
        text = f"---\n{dump_yaml(meta)}---\n\n{agent.prompt.rstrip()}\n"
        (out / "agents" / f"{agent.name}.md").write_text(text, encoding="utf-8")

    servers = {}
    for s in brain.mcp.values():
        spec: dict[str, Any] = {"transport": s.transport, "description": s.description or None}
        if s.transport == "http":
            spec.update(url=s.url, headers=s.headers or None, bearer_token_env=s.bearer_token_env)
        else:
            spec.update(command=s.command, args=s.args or None, env=s.env or None)
        tools = {k: v for k, v in (("include", s.include_tools), ("exclude", s.exclude_tools)) if v}
        if tools:
            spec["tools"] = tools
        if s.targets:
            spec["targets"] = s.targets
        servers[s.name] = {k: v for k, v in spec.items() if v is not None}
    if servers:
        (out / "mcp.yaml").write_text(dump_yaml({"servers": servers}), encoding="utf-8")

    hooks = []
    for h in brain.hooks:
        entry: dict[str, Any] = {"name": h.name, "event": h.events, "run": h.run}
        if h.tools is not None:
            entry["tools"] = h.tools
        if h.timeout != 30:
            entry["timeout"] = h.timeout
        if h.compat != "canonical":
            entry["compat"] = h.compat
        if h.targets:
            entry["targets"] = h.targets
        hooks.append(entry)
    (out / "hooks.yaml").write_text(dump_yaml({"hooks": hooks}), encoding="utf-8")

    p = brain.policy
    policy: dict[str, Any] = {
        "fail_closed": p.fail_closed,
        "shell": {"deny": _rules(p.shell_deny), "ask": _rules(p.shell_ask)},
        "paths": {"protected": p.protected_paths, "readonly": p.readonly_paths, "protect_generated": p.protect_generated},
        "secrets": {"scan_prompts": p.scan_prompts_for_secrets, "patterns": _rules(p.secret_patterns)},
    }
    if p.mcp_allow is not None:
        policy["mcp"] = {"allow": p.mcp_allow}
    (out / "policy.yaml").write_text(dump_yaml({"policy": policy}), encoding="utf-8")

    seen: set[str] = set()
    for m in brain.memories:
        slug = m.slug if m.slug not in seen else f"{m.origin}-{m.slug}"
        seen.add(slug)
        meta = {"title": m.title, "kind": m.kind, "tags": m.tags or None, "pin": m.pin or None, "status": m.status, "created": m.created or None,
                "origin": m.origin if m.origin != "local" else None}
        mdir = out / "memory" / m.kind
        mdir.mkdir(parents=True, exist_ok=True)
        (mdir / f"{slug}.md").write_text(frontmatter.render(meta, m.body), encoding="utf-8")
    return out


def tar_brain(root: Path) -> bytes:
    """gzip-compressed tar of ``<root>/.brain`` (regular files only)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        base = Path(root)
        for path in sorted((base / ".brain").rglob("*")):
            if path.is_file() and not path.is_symlink():
                tf.add(path, arcname=path.relative_to(base).as_posix(), recursive=False)
    return buf.getvalue()
