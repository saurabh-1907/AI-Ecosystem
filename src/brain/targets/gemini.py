"""Google Gemini CLI adapter.

Native surfaces: AGENTS.md via context.fileName (+ GEMINI.md overlay),
.agents/skills, .gemini/agents/*.md, .gemini/commands/*.toml,
.gemini/settings.json (mcpServers, hooks, model).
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
    dump_toml,
    hook_command,
    hooks_by_native_event,
    model_id,
    overlay,
    report_hooks,
    shared_agents_skills,
    tool_matcher,
)


def _gemini_mcp(server) -> dict[str, Any]:
    if server.transport == "http":
        headers = dict(server.headers)
        if server.bearer_token_env:
            headers["Authorization"] = "Bearer ${%s}" % server.bearer_token_env
        spec: dict[str, Any] = {"httpUrl": server.url}
        if headers:
            spec["headers"] = headers
    else:
        spec = {"command": server.command, "args": list(server.args)}
        if server.env:
            spec["env"] = dict(server.env)
    if server.include_tools:
        spec["includeTools"] = list(server.include_tools)
    if server.exclude_tools:
        spec["excludeTools"] = list(server.exclude_tools)
    return spec


class Gemini(Target):
    name = "gemini"
    layout = {
        "instructions": "AGENTS.md via settings context.fileName (+ GEMINI.md overlay)",
        "skills": ".agents/skills/<name>/SKILL.md",
        "subagents": ".gemini/agents/<name>.md",
        "commands": ".gemini/commands/<name>.toml",
        "mcp": ".gemini/settings.json mcpServers",
        "hooks": ".gemini/settings.json hooks",
        "policy": "hooks (BeforeTool, BeforeAgent)",
    }

    def compile(self, ctx: Context) -> list[OutputFile]:
        b = ctx.brain
        out: list[OutputFile] = []
        settings: dict[str, Any] = {}
        files = ["AGENTS.md"]
        extra = overlay(b, "gemini")
        if extra:
            out.append(OutputFile.text("GEMINI.md", f"{HEADER_MD}\n{extra}\n", self.name))
            files.append("GEMINI.md")
        settings["context"] = {"fileName": files}
        ctx.ok(self.name, "instructions", "reads AGENTS.md via context.fileName" + (" + GEMINI.md overlay" if extra else ""))

        model = model_id(default_model(b, self.name))
        if model:
            settings["model"] = {"name": model}

        out.extend(shared_agents_skills(ctx, self.name))
        for skill in b.skills.values():
            if skill.invocation in ("user", "both"):
                prompt = f"Use the `{skill.name}` skill to handle this request.\n\n{{{{args}}}}\n"
                toml = dump_toml({"description": skill.description, "prompt": prompt})
                out.append(OutputFile.text(f".gemini/commands/{skill.name}.toml", toml, self.name))
        if any(s.invocation == "user" for s in b.skills.values()):
            ctx.degraded(self.name, "user-only skills", "Gemini has no 'user-only' skill flag; exposed as /commands and skill stays model-discoverable")

        for agent in b.agents.values():
            meta: dict[str, Any] = {"name": agent.name, "description": agent.description, "kind": "local"}
            if agent.tools is not None:
                caps = [c for c in agent.tools if c != "agent"]
                meta["tools"] = agent_tool_names(self.name, caps)
                if "agent" in agent.tools:
                    ctx.degraded(self.name, f"agent {agent.name}", "Gemini subagents cannot call other subagents")
            m = model_id(b.resolve_model(agent.model, self.name))
            if m:
                meta["model"] = m
            elif agent.model not in ("inherit", ""):
                ctx.degraded(self.name, f"agent {agent.name}", f"profile '{agent.model}' has no gemini model; inherits")
            if agent.temperature is not None:
                meta["temperature"] = agent.temperature
            if agent.max_turns:
                meta["max_turns"] = agent.max_turns
            body = agent.prompt
            if agent.skills:
                body += "\n\nActivate these skills when relevant: " + ", ".join(agent.skills) + "\n"
            out.append(OutputFile.text(f".gemini/agents/{agent.name}.md", frontmatter.render(meta, body), self.name))
            ctx.ok(self.name, f"agent {agent.name}", "native subagent with isolated tools" if agent.tools is not None else "native subagent")

        servers = all_mcp(b, self.name)
        settings["mcpServers"] = {s.name: _gemini_mcp(s) for s in servers}
        for s in servers:
            ctx.ok(self.name, f"mcp {s.name}", f"{s.transport} server in settings.json")
        if b.policy.mcp_allow is not None:
            settings["mcp"] = {"allowed": sorted({*b.policy.mcp_allow, *(["brain"] if any(s.name == "brain" for s in servers) else [])})}

        grouped = hooks_by_native_event(ctx, self.name)
        hooks: dict[str, list] = {}
        for native, (event, rules) in grouped.items():
            entry: dict[str, Any] = {}
            if event in ("pre_tool", "post_tool"):
                entry["matcher"] = tool_matcher(self.name, rules) or "*"
            entry["hooks"] = [{
                "name": f"enterprise-brain-{event.replace('_', '-')}",
                "type": "command",
                "command": hook_command(b, self.name, event),
                "timeout": (max(r.timeout for r in rules) + 5) * 1000,  # Gemini uses milliseconds
            }]
            hooks[native] = [entry]
        if hooks:
            settings["hooks"] = hooks
            report_hooks(ctx, self.name, grouped)
        out.append(OutputFile.text(".gemini/settings.json", dump_json(settings), self.name))
        return out
