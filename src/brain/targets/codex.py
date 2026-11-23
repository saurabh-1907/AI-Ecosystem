"""OpenAI Codex adapter.

Native surfaces: AGENTS.md (+ AGENTS.override.md for Codex-only overlay),
.agents/skills, .codex/agents/*.toml, .codex/config.toml (MCP, model),
.codex/hooks.json.
"""

from __future__ import annotations

from typing import Any

from .base import (
    ENV_REF,
    HEADER_HASH,
    Context,
    OutputFile,
    Target,
    agents_md,
    all_mcp,
    default_model,
    dump_json,
    dump_toml,
    hook_command,
    hooks_by_native_event,
    overlay,
    report_hooks,
    shared_agents_skills,
    table,
    tool_guidance,
    tool_matcher,
)
from ..frontmatter import dump_yaml


def _model_fields(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return {"model": value.get("model"), "model_reasoning_effort": value.get("effort")}
    return {"model": str(value)}


class Codex(Target):
    name = "codex"
    layout = {
        "instructions": "AGENTS.md (+ AGENTS.override.md overlay)",
        "skills": ".agents/skills/<name>/SKILL.md",
        "subagents": ".codex/agents/<name>.toml",
        "commands": "user-invocable skills ($name)",
        "mcp": ".codex/config.toml [mcp_servers]",
        "hooks": ".codex/hooks.json",
        "policy": "hooks (shell, apply_patch, MCP)",
    }

    def _mcp(self, ctx: Context, server) -> dict[str, Any]:
        spec: dict[str, Any] = {}
        if server.transport == "http":
            spec["url"] = server.url
            if server.bearer_token_env:
                spec["bearer_token_env_var"] = server.bearer_token_env
            static, from_env = {}, {}
            for k, v in server.headers.items():
                m = ENV_REF.fullmatch(v)
                if m:
                    from_env[k] = m.group(1)
                elif ENV_REF.search(v):
                    ctx.degraded(self.name, f"mcp {server.name}", f"header {k} mixes text and env vars; Codex only supports whole-value env headers")
                    static[k] = v
                else:
                    static[k] = v
            if static:
                spec["http_headers"] = static
            if from_env:
                spec["env_http_headers"] = from_env
        else:
            spec["command"] = server.command
            spec["args"] = list(server.args)
            if any(ENV_REF.search(a) for a in server.args):
                ctx.degraded(self.name, f"mcp {server.name}", "Codex does not expand ${VAR} in args; pass the value through env instead")
            env, passthrough = {}, []
            for k, v in server.env.items():
                m = ENV_REF.fullmatch(v)
                if m and m.group(1) == k:
                    passthrough.append(k)
                elif m:
                    passthrough.append(m.group(1))
                    ctx.degraded(self.name, f"mcp {server.name}", f"env {k}=${{{m.group(1)}}} cannot be renamed in Codex; forwarded {m.group(1)} as-is")
                else:
                    env[k] = v
            if env:
                spec["env"] = env
            if passthrough:
                spec["env_vars"] = passthrough
        if server.include_tools:
            spec["enabled_tools"] = list(server.include_tools)
        if server.exclude_tools:
            spec["disabled_tools"] = list(server.exclude_tools)
        return table(**spec)

    def compile(self, ctx: Context) -> list[OutputFile]:
        b = ctx.brain
        out: list[OutputFile] = [OutputFile.text("AGENTS.md", agents_md(b), self.name)]
        extra = overlay(b, "codex")
        if extra:
            # Codex prefers AGENTS.override.md over AGENTS.md in the same directory.
            out.append(OutputFile.text("AGENTS.override.md", agents_md(b) + "\n" + extra + "\n", self.name))
            ctx.degraded(self.name, "instructions", "Codex-only overlay written to AGENTS.override.md (replaces AGENTS.md for Codex)")
        else:
            ctx.ok(self.name, "instructions", "AGENTS.md")

        out.extend(shared_agents_skills(ctx, self.name))
        for skill in b.skills.values():
            if skill.invocation == "user":
                yaml_text = HEADER_HASH + "\n" + dump_yaml({"policy": {"allow_implicit_invocation": False}})
                out.append(OutputFile.text(f".agents/skills/{skill.name}/agents/openai.yaml", yaml_text, self.name))
                ctx.degraded(self.name, f"skill {skill.name}", "user-only invocation mapped to policy.allow_implicit_invocation=false")

        for agent in b.agents.values():
            data: dict[str, Any] = {"name": agent.name, "description": agent.description}
            fields = _model_fields(b.resolve_model(agent.model, self.name))
            data.update({k: v for k, v in fields.items() if v})
            if agent.model not in ("inherit", "") and not fields:
                ctx.degraded(self.name, f"agent {agent.name}", f"profile '{agent.model}' has no codex model; inherits")
            instructions = agent.prompt
            if agent.skills:
                instructions += "\n\n## Skills\nUse these skills when relevant: " + ", ".join(f"${s}" for s in agent.skills) + "\n"
            instructions += tool_guidance(agent.tools, "agent")
            data["developer_instructions"] = instructions.rstrip() + "\n"
            if agent.tools is not None and "shell" not in agent.tools:
                data["features"] = table(shell_tool=False)
            if agent.tools is not None:
                ctx.degraded(self.name, f"agent {agent.name}", "Codex agents inherit parent sandbox; tool scope is advisory (shell disabled when not granted)")
            else:
                ctx.ok(self.name, f"agent {agent.name}", "custom agent TOML")
            out.append(OutputFile.text(f".codex/agents/{agent.name}.toml", dump_toml(data), self.name))

        config: dict[str, Any] = {}
        config.update({k: v for k, v in _model_fields(default_model(b, self.name)).items() if v})
        servers = all_mcp(b, self.name)
        if servers:
            config["mcp_servers"] = {s.name: self._mcp(ctx, s) for s in servers}
            for s in servers:
                ctx.ok(self.name, f"mcp {s.name}", f"{s.transport} server in .codex/config.toml")
        out.append(OutputFile.text(".codex/config.toml", dump_toml(config), self.name))

        grouped = hooks_by_native_event(ctx, self.name)
        hooks: dict[str, list] = {}
        for native, (event, rules) in grouped.items():
            entry: dict[str, Any] = {}
            if event in ("pre_tool", "post_tool"):
                matcher = tool_matcher(self.name, rules)
                if matcher:
                    entry["matcher"] = matcher
            entry["hooks"] = [{
                "type": "command",
                "command": hook_command(b, self.name, event),
                "timeout": max(r.timeout for r in rules) + 5,
                "statusMessage": "Enterprise Brain",
            }]
            hooks[native] = [entry]
        if hooks:
            out.append(OutputFile.text(".codex/hooks.json", dump_json({"description": "Generated by Enterprise Brain. Edit .brain/hooks.yaml.", "hooks": hooks}), self.name))
            report_hooks(ctx, self.name, grouped, "via universal runtime (trust once with /hooks; re-trust after policy changes)")
        return out
