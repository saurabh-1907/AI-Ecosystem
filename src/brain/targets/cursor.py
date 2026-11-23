"""Cursor adapter.

Native surfaces: AGENTS.md (+ .cursor/rules overlay), .agents/skills,
.cursor/agents/*.md, .cursor/commands/*.md, .cursor/mcp.json, .cursor/hooks.json.
"""

from __future__ import annotations

from typing import Any

from .. import frontmatter
from .base import (
    HEADER_MD,
    Context,
    OutputFile,
    Target,
    all_mcp,
    default_model,
    dump_json,
    env_ref,
    hook_command,
    hooks_by_native_event,
    model_id,
    overlay,
    report_hooks,
    shared_agents_skills,
    tool_guidance,
    tool_matcher,
)


def _cursor_mcp(server) -> dict[str, Any]:
    if server.transport == "http":
        headers = {k: env_ref(v, "cursor") for k, v in server.headers.items()}
        if server.bearer_token_env:
            headers["Authorization"] = "Bearer ${env:%s}" % server.bearer_token_env
        spec: dict[str, Any] = {"url": server.url}
        if headers:
            spec["headers"] = headers
        return spec
    spec = {"command": server.command, "args": [env_ref(a, "cursor") for a in server.args]}
    if server.env:
        spec["env"] = {k: env_ref(v, "cursor") for k, v in server.env.items()}
    return spec


class Cursor(Target):
    name = "cursor"
    layout = {
        "instructions": "AGENTS.md (+ .cursor/rules/brain-overlay.mdc)",
        "skills": ".agents/skills/<name>/SKILL.md",
        "subagents": ".cursor/agents/<name>.md",
        "commands": ".cursor/commands/<name>.md",
        "mcp": ".cursor/mcp.json",
        "hooks": ".cursor/hooks.json",
        "policy": "hooks (preToolUse, beforeSubmitPrompt)",
    }

    def compile(self, ctx: Context) -> list[OutputFile]:
        b = ctx.brain
        out: list[OutputFile] = []
        extra = overlay(b, "cursor")
        if extra:
            rule = frontmatter.render({"description": "Enterprise Brain Cursor-specific instructions", "alwaysApply": True}, f"{HEADER_MD}\n{extra}")
            out.append(OutputFile.text(".cursor/rules/brain-overlay.mdc", rule, self.name))
        ctx.ok(self.name, "instructions", "AGENTS.md" + (" + always-apply rule overlay" if extra else ""))

        out.extend(shared_agents_skills(ctx, self.name))
        for skill in b.skills.values():
            if skill.invocation in ("user", "both"):
                text = f"{HEADER_MD}\nUse the `{skill.name}` skill to handle this request: {skill.description}\n"
                out.append(OutputFile.text(f".cursor/commands/{skill.name}.md", text, self.name))

        for agent in b.agents.values():
            meta: dict[str, Any] = {"name": agent.name, "description": agent.description}
            m = model_id(b.resolve_model(agent.model, self.name))
            if m:
                meta["model"] = m
            elif agent.model not in ("inherit", ""):
                ctx.degraded(self.name, f"agent {agent.name}", f"profile '{agent.model}' has no cursor model; inherits")
            if agent.readonly:
                meta["readonly"] = True
            body = agent.prompt + tool_guidance(agent.tools, "agent")
            out.append(OutputFile.text(f".cursor/agents/{agent.name}.md", frontmatter.render(meta, body), self.name))
            if agent.tools is not None and not agent.readonly:
                ctx.degraded(self.name, f"agent {agent.name}", "Cursor subagents only support readonly; finer tool scope is advisory")
            else:
                ctx.ok(self.name, f"agent {agent.name}", "custom subagent" + (" (readonly)" if agent.readonly else ""))

        servers = all_mcp(b, self.name)
        out.append(OutputFile.text(".cursor/mcp.json", dump_json({"mcpServers": {s.name: _cursor_mcp(s) for s in servers}}), self.name))
        for s in servers:
            if s.include_tools or s.exclude_tools:
                ctx.degraded(self.name, f"mcp {s.name}", "tool include/exclude enforced by the brain policy hook, not mcp.json")
            else:
                ctx.ok(self.name, f"mcp {s.name}", f"{s.transport} server in .cursor/mcp.json")
        if model_id(default_model(b, self.name)):
            ctx.dropped(self.name, "models.default", "Cursor's session model is chosen in the app, not in project files")

        grouped = hooks_by_native_event(ctx, self.name)
        hooks: dict[str, list] = {}
        for native, (event, rules) in grouped.items():
            entry: dict[str, Any] = {"command": hook_command(b, self.name, event), "timeout": max(r.timeout for r in rules) + 5}
            if event in ("pre_tool", "post_tool"):
                matcher = tool_matcher(self.name, rules)
                if matcher:
                    entry["matcher"] = matcher
            if event in ("pre_tool", "subagent_start") and b.policy.fail_closed:
                entry["failClosed"] = True
            if event == "stop":
                entry["loop_limit"] = 5
            hooks[native] = [entry]
        if hooks:
            out.append(OutputFile.text(".cursor/hooks.json", dump_json({"version": 1, "hooks": hooks}), self.name))
            report_hooks(ctx, self.name, grouped)
        return out
