"""Load and validate a ``.brain/`` directory (plus any brains it extends).

Layout::

    .brain/
      brain.yaml            manifest: name, targets, runtime, model profiles, extends
      instructions/*.md     ordered instruction fragments (optional ``targets:`` frontmatter)
      skills/<name>/SKILL.md  Agent Skills standard (+ brain extensions)
      agents/<name>.md      subagents (frontmatter + system prompt body)
      mcp.yaml              MCP servers
      hooks.yaml            lifecycle hooks (canonical events)
      policy.yaml           guardrails enforced by the universal hook runtime
      memory/**/*.md        durable organisational memory (decisions, facts, runbooks)

``extends`` lets a repository brain inherit an organisation brain. Inherited
policy rules and hooks are *locked*: a repository can add guardrails but can
never remove the organisation's.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from . import frontmatter
from .model import (
    CAPABILITIES,
    EVENTS,
    TARGET_NAMES,
    Agent,
    Brain,
    Diagnostic,
    HookRule,
    Instruction,
    McpServer,
    Memory,
    ModelProfile,
    Policy,
    Rule,
    Runtime,
    Skill,
    valid_name,
)

SKILL_SKIP = {"SKILL.md", ".DS_Store"}


class BrainNotFound(FileNotFoundError):
    pass


def find_root(start: Path | None = None) -> Path:
    """Walk up from ``start`` until a directory containing ``.brain/brain.yaml``."""
    here = (start or Path.cwd()).resolve()
    for candidate in [here, *here.parents]:
        if (candidate / ".brain" / "brain.yaml").is_file():
            return candidate
    raise BrainNotFound(f"no .brain/brain.yaml found at or above {here}")


def _read_yaml(path: Path, diags: list[Diagnostic]) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        diags.append(Diagnostic("error", str(path), f"invalid YAML: {exc}"))
        return {}
    if not isinstance(data, dict):
        diags.append(Diagnostic("error", str(path), "top level must be a mapping"))
        return {}
    return data


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        # Agent Skills spec allows a space- or comma-delimited string.
        return [v for v in value.replace(",", " ").split() if v]
    return [str(v) for v in value]


def _check_caps(caps: list[str], where: str, diags: list[Diagnostic]) -> list[str]:
    out = []
    for cap in caps:
        base = cap.split(":", 1)[0]
        if base not in CAPABILITIES:
            diags.append(
                Diagnostic(
                    "error",
                    where,
                    f"unknown capability '{cap}' (use one of: {', '.join(CAPABILITIES)}; "
                    "mcp may be scoped as mcp:<server>)",
                )
            )
            continue
        out.append(cap)
    return out


def _check_targets(value: Any, where: str, diags: list[Diagnostic]) -> list[str] | None:
    if value is None:
        return None
    targets = _as_list(value)
    for t in targets:
        if t not in TARGET_NAMES:
            diags.append(Diagnostic("error", where, f"unknown target '{t}'"))
    return [t for t in targets if t in TARGET_NAMES]


# --------------------------------------------------------------------------- parts


def _load_instructions(bdir: Path, origin: str, diags: list[Diagnostic]) -> list[Instruction]:
    out: list[Instruction] = []
    idir = bdir / "instructions"
    if not idir.is_dir():
        return out
    for path in sorted(idir.glob("*.md")):
        try:
            meta, body = frontmatter.parse(path.read_text(encoding="utf-8"))
        except frontmatter.FrontmatterError as exc:
            diags.append(Diagnostic("error", str(path), str(exc)))
            continue
        out.append(
            Instruction(
                name=path.stem,
                body=body.strip(),
                targets=_check_targets(meta.get("targets"), str(path), diags),
                source=str(path),
                origin=origin,
            )
        )
    return out


def _load_skills(bdir: Path, origin: str, diags: list[Diagnostic]) -> dict[str, Skill]:
    out: dict[str, Skill] = {}
    sdir = bdir / "skills"
    if not sdir.is_dir():
        return out
    for skill_md in sorted(sdir.glob("*/SKILL.md")):
        where = str(skill_md)
        try:
            meta, body = frontmatter.parse(skill_md.read_text(encoding="utf-8"))
        except frontmatter.FrontmatterError as exc:
            diags.append(Diagnostic("error", where, str(exc)))
            continue
        name = str(meta.get("name") or "")
        desc = str(meta.get("description") or "").strip()
        if not valid_name(name):
            diags.append(Diagnostic("error", where, f"invalid skill name '{name}' (lowercase, digits, single hyphens, <=64 chars)"))
            continue
        if name != skill_md.parent.name:
            diags.append(Diagnostic("error", where, f"skill name '{name}' must match its directory '{skill_md.parent.name}'"))
        if not desc or len(desc) > 1024:
            diags.append(Diagnostic("error", where, "description is required and must be <= 1024 characters"))
        invocation = str(meta.get("invocation", "both"))
        if invocation not in ("model", "user", "both"):
            diags.append(Diagnostic("error", where, "invocation must be model, user or both"))
            invocation = "both"
        metadata = meta.get("metadata") or {}
        if not isinstance(metadata, dict):
            diags.append(Diagnostic("error", where, "metadata must be a mapping"))
            metadata = {}
        files = sorted(
            p.relative_to(skill_md.parent).as_posix()
            for p in skill_md.parent.rglob("*")
            if p.is_file() and p.name not in SKILL_SKIP and "__pycache__" not in p.parts
        )
        known = {"name", "description", "license", "compatibility", "metadata", "allowed-tools", "invocation", "argument-hint"}
        for key in meta:
            if key not in known:
                diags.append(Diagnostic("warning", where, f"unknown frontmatter key '{key}' is not portable and will be dropped"))
        out[name] = Skill(
            name=name,
            description=desc,
            body=body,
            source_dir=skill_md.parent,
            license=meta.get("license"),
            compatibility=meta.get("compatibility"),
            metadata={str(k): str(v) for k, v in metadata.items()},
            allowed_tools=_check_caps(_as_list(meta.get("allowed-tools")), where, diags),
            invocation=invocation,
            argument_hint=meta.get("argument-hint"),
            files=files,
            origin=origin,
        )
    return out


def _load_agents(bdir: Path, origin: str, diags: list[Diagnostic]) -> dict[str, Agent]:
    out: dict[str, Agent] = {}
    adir = bdir / "agents"
    if not adir.is_dir():
        return out
    for path in sorted(adir.glob("*.md")):
        where = str(path)
        try:
            meta, body = frontmatter.parse(path.read_text(encoding="utf-8"))
        except frontmatter.FrontmatterError as exc:
            diags.append(Diagnostic("error", where, str(exc)))
            continue
        name = str(meta.get("name") or path.stem)
        if not valid_name(name):
            diags.append(Diagnostic("error", where, f"invalid agent name '{name}'"))
            continue
        desc = str(meta.get("description") or "").strip()
        if not desc:
            diags.append(Diagnostic("error", where, "description is required (it drives automatic delegation)"))
        if not body.strip():
            diags.append(Diagnostic("error", where, "agent body (system prompt) must not be empty"))
        tools = meta.get("tools")
        out[name] = Agent(
            name=name,
            description=desc,
            prompt=body.strip(),
            model=str(meta.get("model", "inherit")),
            tools=None if tools is None else _check_caps(_as_list(tools), where, diags),
            skills=_as_list(meta.get("skills")),
            max_turns=meta.get("max_turns"),
            temperature=meta.get("temperature"),
            source=where,
            origin=origin,
        )
    return out


def _load_mcp(bdir: Path, origin: str, diags: list[Diagnostic]) -> dict[str, McpServer]:
    path = bdir / "mcp.yaml"
    data = _read_yaml(path, diags)
    out: dict[str, McpServer] = {}
    for name, spec in (data.get("servers") or {}).items():
        where = f"{path}:{name}"
        if not isinstance(spec, dict):
            diags.append(Diagnostic("error", where, "server spec must be a mapping"))
            continue
        transport = spec.get("transport") or ("http" if spec.get("url") else "stdio")
        if transport not in ("stdio", "http"):
            diags.append(Diagnostic("error", where, "transport must be stdio or http (SSE is deprecated in MCP and unsupported by Codex)"))
            continue
        if transport == "stdio" and not spec.get("command"):
            diags.append(Diagnostic("error", where, "stdio server needs a command"))
            continue
        if transport == "http" and not spec.get("url"):
            diags.append(Diagnostic("error", where, "http server needs a url"))
            continue
        tools = spec.get("tools") or {}
        out[str(name)] = McpServer(
            name=str(name),
            transport=transport,
            command=spec.get("command"),
            args=[str(a) for a in spec.get("args") or []],
            env={str(k): str(v) for k, v in (spec.get("env") or {}).items()},
            url=spec.get("url"),
            headers={str(k): str(v) for k, v in (spec.get("headers") or {}).items()},
            bearer_token_env=spec.get("bearer_token_env"),
            include_tools=_as_list(tools.get("include")),
            exclude_tools=_as_list(tools.get("exclude")),
            targets=_check_targets(spec.get("targets"), where, diags),
            description=str(spec.get("description", "")),
            origin=origin,
        )
    return out


def _load_hooks(bdir: Path, origin: str, diags: list[Diagnostic]) -> list[HookRule]:
    path = bdir / "hooks.yaml"
    data = _read_yaml(path, diags)
    out: list[HookRule] = []
    for i, spec in enumerate(data.get("hooks") or []):
        where = f"{path}[{i}]"
        if not isinstance(spec, dict) or not spec.get("run") or not spec.get("event"):
            diags.append(Diagnostic("error", where, "hook needs 'event' and 'run'"))
            continue
        events = _as_list(spec["event"])
        if events == ["*"]:
            events = list(EVENTS)
        bad = [e for e in events if e not in EVENTS]
        if bad:
            diags.append(Diagnostic("error", where, f"unknown event(s) {bad}; use {list(EVENTS)}"))
            continue
        compat = spec.get("compat", "canonical")
        if compat not in ("canonical", "claude"):
            diags.append(Diagnostic("error", where, "compat must be 'canonical' or 'claude'"))
            continue
        tools = spec.get("tools")
        out.append(
            HookRule(
                name=str(spec.get("name") or f"hook-{i}"),
                events=events,
                run=str(spec["run"]),
                tools=None if tools is None else _check_caps(_as_list(tools), where, diags),
                timeout=int(spec.get("timeout", 30)),
                compat=compat,
                targets=_check_targets(spec.get("targets"), where, diags),
                origin=origin,
            )
        )
    return out


def _rules(items: Any, locked: bool) -> list[Rule]:
    out = []
    for item in items or []:
        if isinstance(item, str):
            out.append(Rule(pattern=item, reason="blocked by policy", locked=locked))
        elif isinstance(item, dict) and item.get("pattern"):
            out.append(Rule(pattern=str(item["pattern"]), reason=str(item.get("reason", "blocked by policy")), locked=locked or bool(item.get("locked"))))
    return out


def _load_policy(bdir: Path, locked: bool, diags: list[Diagnostic]) -> Policy:
    import re

    path = bdir / "policy.yaml"
    doc = _read_yaml(path, diags)
    data = doc.get("policy", doc) or {}
    shell = data.get("shell") or {}
    paths = data.get("paths") or {}
    secrets = data.get("secrets") or {}
    mcp = data.get("mcp") or {}
    policy = Policy(
        fail_closed=bool(data.get("fail_closed", True)),
        shell_deny=_rules(shell.get("deny"), locked),
        shell_ask=_rules(shell.get("ask"), locked),
        protected_paths=_as_list(paths.get("protected")),
        readonly_paths=_as_list(paths.get("readonly")),
        protect_generated=bool(paths.get("protect_generated", True)),
        scan_prompts_for_secrets=bool(secrets.get("scan_prompts", True)),
        secret_patterns=_rules(secrets.get("patterns"), locked),
        mcp_allow=None if mcp.get("allow") is None else _as_list(mcp.get("allow")),
    )
    for rule in [*policy.shell_deny, *policy.shell_ask, *policy.secret_patterns]:
        try:
            re.compile(rule.pattern)
        except re.error as exc:
            diags.append(Diagnostic("error", str(path), f"invalid regex {rule.pattern!r}: {exc}"))
    return policy


def _load_memory(bdir: Path, origin: str, diags: list[Diagnostic]) -> list[Memory]:
    out: list[Memory] = []
    mdir = bdir / "memory"
    if not mdir.is_dir():
        return out
    for path in sorted(mdir.rglob("*.md")):
        try:
            meta, body = frontmatter.parse(path.read_text(encoding="utf-8"))
        except frontmatter.FrontmatterError as exc:
            diags.append(Diagnostic("error", str(path), str(exc)))
            continue
        out.append(
            Memory(
                slug=path.stem,
                title=str(meta.get("title") or path.stem.replace("-", " ")),
                kind=str(meta.get("kind") or (path.parent.name if path.parent != mdir else "fact")),
                body=body.strip(),
                tags=_as_list(meta.get("tags")),
                pin=bool(meta.get("pin", False)),
                status=str(meta.get("status", "active")),
                created=str(meta.get("created", "")),
                path=path.relative_to(bdir.parent).as_posix(),
                origin=origin,
            )
        )
    return out


def _load_profiles(models: dict[str, Any]) -> dict[str, ModelProfile]:
    out = {}
    for name, spec in (models.get("profiles") or {}).items():
        spec = dict(spec or {})
        desc = str(spec.pop("description", ""))
        out[str(name)] = ModelProfile(name=str(name), per_target=spec, description=desc)
    return out


# --------------------------------------------------------------------------- merge


def _merge_policy(base: Policy, local: Policy) -> Policy:
    allow = local.mcp_allow
    if base.mcp_allow is not None:
        allow = base.mcp_allow if allow is None else [s for s in allow if s in base.mcp_allow]
    return Policy(
        fail_closed=base.fail_closed or local.fail_closed,
        shell_deny=[*base.shell_deny, *local.shell_deny],
        shell_ask=[*base.shell_ask, *local.shell_ask],
        protected_paths=[*base.protected_paths, *local.protected_paths],
        readonly_paths=[*base.readonly_paths, *local.readonly_paths],
        protect_generated=base.protect_generated or local.protect_generated,
        scan_prompts_for_secrets=base.scan_prompts_for_secrets or local.scan_prompts_for_secrets,
        secret_patterns=[*base.secret_patterns, *local.secret_patterns],
        mcp_allow=allow,
    )


def _resolve_extend(root: Path, ref: str) -> Path:
    p = (root / ref).resolve()
    if (p / "brain.yaml").is_file() and p.name == ".brain":
        return p.parent
    return p


def load(root: Path | str, _stack: tuple[Path, ...] = ()) -> Brain:
    root = Path(root).resolve()
    bdir = root / ".brain"
    if not (bdir / "brain.yaml").is_file():
        raise BrainNotFound(f"{bdir / 'brain.yaml'} not found")
    diags: list[Diagnostic] = []
    manifest = _read_yaml(bdir / "brain.yaml", diags)
    name = str(manifest.get("name") or root.name)

    # 1. Load parents first (organisation brains).
    parents: list[Brain] = []
    for ref in _as_list(manifest.get("extends")):
        proot = _resolve_extend(root, ref)
        if proot in _stack or proot == root:
            diags.append(Diagnostic("error", "brain.yaml", f"extends cycle via {ref}"))
            continue
        try:
            parent = load(proot, (*_stack, root))
        except BrainNotFound:
            diags.append(Diagnostic("error", "brain.yaml", f"extended brain not found: {ref} -> {proot}"))
            continue
        diags.extend(parent.diagnostics)
        parents.append(parent)

    # 2. Load local parts.
    rt = manifest.get("runtime") or {}
    runtime = Runtime(
        python=str(rt.get("python", "python3")),
        brain_command=_as_list(rt.get("brain_command")) or ["brain"],
        register_mcp=bool(rt.get("register_mcp", True)),
        audit_dir=str(rt.get("audit_dir", ".brain/audit")),
    )
    targets = _check_targets(manifest.get("targets"), "brain.yaml", diags)
    brain = Brain(
        root=root,
        name=name,
        description=str(manifest.get("description", "")),
        targets=targets if targets is not None else list(TARGET_NAMES),
        runtime=runtime,
        extends=_as_list(manifest.get("extends")),
    )

    profiles: dict[str, ModelProfile] = {}
    instructions: list[Instruction] = []
    skills: dict[str, Skill] = {}
    agents: dict[str, Agent] = {}
    mcp: dict[str, McpServer] = {}
    hooks: list[HookRule] = []
    memories: list[Memory] = []
    policy = Policy(fail_closed=False, protect_generated=False, scan_prompts_for_secrets=False)
    have_parent_policy = False

    for parent in parents:
        profiles.update(parent.profiles)
        for ins in parent.instructions:
            instructions.append(Instruction(ins.name, ins.body, ins.targets, ins.source, origin=parent.name))
        for coll, src in ((skills, parent.skills), (agents, parent.agents), (mcp, parent.mcp)):
            for k, v in src.items():
                v.origin = parent.name if v.origin == "local" else v.origin
                coll[k] = v
        for h in parent.hooks:
            h.origin = parent.name if h.origin == "local" else h.origin
            hooks.append(h)
        for m in parent.memories:
            m.origin = parent.name if m.origin == "local" else m.origin
            memories.append(m)
        for r in [*parent.policy.shell_deny, *parent.policy.shell_ask, *parent.policy.secret_patterns]:
            r.locked = True
        policy = _merge_policy(policy, parent.policy) if have_parent_policy else parent.policy
        have_parent_policy = True

    models = manifest.get("models") or {}
    profiles.update(_load_profiles(models))
    default_profile = models.get("default") or next((p.default_profile for p in reversed(parents) if p.default_profile), None)
    instructions.extend(_load_instructions(bdir, "local", diags))
    for kind, coll, loaded in (
        ("skill", skills, _load_skills(bdir, "local", diags)),
        ("agent", agents, _load_agents(bdir, "local", diags)),
        ("mcp server", mcp, _load_mcp(bdir, "local", diags)),
    ):
        for k, v in loaded.items():
            if k in coll:
                diags.append(Diagnostic("warning", kind, f"local {kind} '{k}' overrides inherited one from '{coll[k].origin}'"))
            coll[k] = v
    hooks.extend(_load_hooks(bdir, "local", diags))
    memories.extend(_load_memory(bdir, "local", diags))
    local_policy = _load_policy(bdir, False, diags)
    policy = _merge_policy(policy, local_policy) if have_parent_policy else local_policy

    brain.profiles = profiles
    brain.default_profile = default_profile
    if default_profile and default_profile not in profiles:
        diags.append(Diagnostic("error", "brain.yaml", f"models.default '{default_profile}' is not a defined profile"))
    brain.instructions = instructions
    brain.skills = skills
    brain.agents = agents
    brain.mcp = mcp
    brain.hooks = hooks
    brain.memories = memories
    brain.policy = policy

    # 3. Cross-reference validation.
    for agent in agents.values():
        if agent.model not in ("inherit", "") and agent.model not in profiles:
            diags.append(Diagnostic("error", agent.source, f"model '{agent.model}' is not a profile in brain.yaml models.profiles (never pin vendor model ids in agents)"))
        for s in agent.skills:
            if s not in skills:
                diags.append(Diagnostic("warning", agent.source, f"references unknown skill '{s}'"))
    if policy.mcp_allow is not None:
        for s in mcp:
            if s not in policy.mcp_allow and s != "brain":
                diags.append(Diagnostic("warning", "mcp.yaml", f"server '{s}' is configured but not in policy mcp.allow; its tool calls will be denied"))
    brain.diagnostics = diags
    return brain
