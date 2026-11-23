"""Claude Code adapter.

Native surfaces: CLAUDE.md (imports AGENTS.md), .claude/skills, .claude/agents,
.mcp.json, .claude/settings.json (hooks, permissions, model).
"""

from __future__ import annotations

from typing import Any

from .. import frontmatter
from .base import (
    HEADER_MD,
    Context,
    OutputFile,
    Target,
    agent_tool_names,
    all_mcp,
    default_model,
    dump_json,
    hook_command,
    hooks_by_native_event,
    model_id,
    overlay,
    report_hooks,
    skill_files,
    tool_matcher,
)


def _claude_mcp(server) -> dict[str, Any]:
    if server.transport == "http":
        headers = dict(server.headers)
        if server.bearer_token_env:
            headers["Authorization"] = "Bearer ${%s}" % server.bearer_token_env
        out: dict[str, Any] = {"type": "http", "url": server.url}
        if headers:
            out["headers"] = headers
        return out
    out = {"command": server.command, "args": list(server.args)}
    if server.env:
        out["env"] = dict(server.env)
    return out


class Claude(Target):
    name = "claude"
    layout = {
        "instructions": "CLAUDE.md (imports @AGENTS.md)",
        "skills": ".claude/skills/<name>/SKILL.md",
        "subagents": ".claude/agents/<name>.md",
        "commands": "user-invocable skills (/name)",
        "mcp": ".mcp.json",
        "hooks": ".claude/settings.json hooks",
        "policy": "hooks + permissions.deny",
    }

    def compile(self, ctx: Context) -> list[OutputFile]:
        b = ctx.brain
        out: list[OutputFile] = []

        # Instructions: one shared body, Claude-only overlay appended.
        extra = overlay(b, "claude")
        claude_md = f"{HEADER_MD}\n@AGENTS.md\n"
        if extra:
            claude_md += f"\n{extra}\n"
        out.append(OutputFile.text("CLAUDE.md", claude_md, self.name))
        ctx.ok(self.name, "instructions", "CLAUDE.md imports the shared AGENTS.md")

        # Skills: Claude reads .claude/skills (not .agents/skills).
        for skill in b.skills.values():
            meta: dict[str, Any] = {"name": skill.name, "description": skill.description}
            if skill.allowed_tools:
                meta["allowed-tools"] = ", ".join(agent_tool_names("claude", skill.allowed_tools))
            if skill.argument_hint:
                meta["argument-hint"] = skill.argument_hint
            if skill.invocation == "user":
                meta["disable-model-invocation"] = True
            if skill.invocation == "model":
                meta["user-invocable"] = False
            if skill.license:
                meta["license"] = skill.license
            if skill.metadata:
                meta["metadata"] = dict(skill.metadata)
            dest = f".claude/skills/{skill.name}"
            out.append(OutputFile.text(f"{dest}/SKILL.md", frontmatter.render(meta, skill.body), self.name))
            out.extend(skill_files(skill, dest, self.name))
            ctx.ok(self.name, f"skill {skill.name}", "native skill; allowed-tools enforced" if skill.allowed_tools else "native skill")

        # Subagents.
        for agent in b.agents.values():
            meta = {"name": agent.name, "description": agent.description}
            if agent.tools is not None:
                meta["tools"] = ", ".join(agent_tool_names("claude", agent.tools))
            model = model_id(b.resolve_model(agent.model, "claude"))
            if model:
                meta["model"] = model
            elif agent.model not in ("inherit", ""):
                ctx.degraded(self.name, f"agent {agent.name}", f"profile '{agent.model}' has no claude model; inherits session model")
            if agent.skills:
                meta["skills"] = list(agent.skills)
            if agent.max_turns:
                meta["maxTurns"] = agent.max_turns
            out.append(OutputFile.text(f".claude/agents/{agent.name}.md", frontmatter.render(meta, agent.prompt), self.name))
            ctx.ok(self.name, f"agent {agent.name}", "native subagent with tool allowlist" if agent.tools is not None else "native subagent")

        # MCP.
        servers = all_mcp(b, self.name)
        mcp = {"mcpServers": {s.name: _claude_mcp(s) for s in servers}}
        out.append(OutputFile.text(".mcp.json", dump_json(mcp), self.name))
        deny: list[str] = []
        for s in servers:
            for tool in s.exclude_tools:
                deny.append(f"mcp__{s.name}__{tool}")
            if s.include_tools:
                ctx.degraded(self.name, f"mcp {s.name}", "tools.include not expressible in .mcp.json; use exclude or policy.mcp")
            ctx.ok(self.name, f"mcp {s.name}", f"{s.transport} server in .mcp.json")

        # Settings: hooks + permissions + default model.
        settings: dict[str, Any] = {}
        model = model_id(default_model(b, self.name))
        if model:
            settings["model"] = model
        for pat in b.policy.protected_paths:
            deny += [f"Read({pat})", f"Edit({pat})"]
        permissions: dict[str, Any] = {}
        if deny:
            permissions["deny"] = deny
        if permissions:
            settings["permissions"] = permissions
        settings["enabledMcpjsonServers"] = [s.name for s in servers]
        hooks: dict[str, list] = {}
        grouped = hooks_by_native_event(ctx, self.name)
        for native, (event, rules) in grouped.items():
            entry: dict[str, Any] = {}
            if event in ("pre_tool", "post_tool"):
                matcher = tool_matcher(self.name, rules)
                entry["matcher"] = matcher or "*"
            entry["hooks"] = [{"type": "command", "command": hook_command(b, self.name, event), "timeout": max(r.timeout for r in rules) + 5}]
            hooks[native] = [entry]
        report_hooks(ctx, self.name, grouped)
        if hooks:
            settings["hooks"] = hooks
        out.append(OutputFile.text(".claude/settings.json", dump_json(settings), self.name))
        return out
