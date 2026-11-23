"""Every generated file must be valid in its native format and carry the right semantics."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import yaml

from brain import compiler, frontmatter, loader
from brain.runtime.brain_hook import bundle_digest
from brain.targets.base import SHA_PLACEHOLDER


def _json(root: Path, rel: str) -> dict:
    return json.loads((root / rel).read_text())


def _toml(root: Path, rel: str) -> dict:
    return tomllib.loads((root / rel).read_text())


def _fm(root: Path, rel: str) -> tuple[dict, str]:
    return frontmatter.parse((root / rel).read_text())


def test_all_native_files_parse(compiled: Path):
    for rel in (".mcp.json", ".claude/settings.json", ".gemini/settings.json", ".cursor/mcp.json", ".cursor/hooks.json", ".codex/hooks.json", "opencode.json", ".brain/runtime/bundle.json"):
        _json(compiled, rel)
    for rel in (".codex/config.toml", ".codex/agents/reviewer.toml", ".gemini/commands/release-notes.toml"):
        _toml(compiled, rel)
    yaml.safe_load((compiled / ".brain/runtime/gateway/litellm.config.yaml").read_text())
    for rel in compiled.glob(".*/agents/*.md"):
        meta, body = _fm(compiled, str(rel.relative_to(compiled)))
        assert meta and body.strip()


def test_digest_substituted_and_verifiable(compiled: Path):
    for p in compiled.rglob("*"):
        if p.is_file() and ".brain/audit" not in str(p):
            assert SHA_PLACEHOLDER not in p.read_text(errors="ignore"), p
    lock = _json(compiled, ".brain/brain.lock.json")
    bundle = (compiled / ".brain/runtime/bundle.json").read_bytes()
    script = (compiled / ".brain/runtime/brain_hook.py").read_bytes()
    assert bundle_digest(bundle, script) == lock["digest"]
    assert lock["digest"] in (compiled / ".claude/settings.json").read_text()


def test_instructions_shared_once(compiled: Path):
    agents = (compiled / "AGENTS.md").read_text()
    assert "Acme engineering principles" in agents and "Payments platform" in agents
    assert "Claude Code notes" not in agents  # claude-only overlay stays out of AGENTS.md
    claude = (compiled / "CLAUDE.md").read_text()
    assert "@AGENTS.md" in claude and "Claude Code notes" in claude
    assert _json(compiled, ".gemini/settings.json")["context"]["fileName"] == ["AGENTS.md"]
    assert _json(compiled, "opencode.json")["instructions"] == [".opencode/brain-overlay.md"]


def test_skills_portable_and_claude_native(compiled: Path):
    meta, body = _fm(compiled, ".agents/skills/release-notes/SKILL.md")
    assert meta["name"] == "release-notes" and meta["disable-model-invocation"] is True
    assert "invocation" not in meta and "allowed-tools" not in meta  # brain extensions compiled away
    assert "Tool scope" in body
    cmeta, _ = _fm(compiled, ".claude/skills/code-review/SKILL.md")
    assert cmeta["allowed-tools"] == "Read, Grep, Glob, Bash"
    assert (compiled / ".claude/skills/db-migration/scripts/check_migration.py").stat().st_mode & 0o111
    assert yaml.safe_load((compiled / ".agents/skills/release-notes/agents/openai.yaml").read_text()) == {"policy": {"allow_implicit_invocation": False}}
    gem = _toml(compiled, ".gemini/commands/release-notes.toml")
    assert "{{args}}" in gem["prompt"]


def test_subagents_translate_tools_and_models(compiled: Path):
    c, _ = _fm(compiled, ".claude/agents/reviewer.md")
    assert c["tools"] == "Read, Grep, Glob" and c["model"] == "opus" and c["skills"] == ["code-review"]
    x = _toml(compiled, ".codex/agents/reviewer.toml")
    assert x["model"] == "gpt-6.2-sol" and x["model_reasoning_effort"] == "xhigh"
    assert x["features"]["shell_tool"] is False
    assert "$code-review" in x["developer_instructions"]
    t = _toml(compiled, ".codex/agents/test-runner.toml")
    assert "features" not in t and t["model"] == "gpt-6-luna"
    g, _ = _fm(compiled, ".gemini/agents/reviewer.md")
    assert "run_shell_command" not in g["tools"] and "read_file" in g["tools"]
    cu, _ = _fm(compiled, ".cursor/agents/reviewer.md")
    assert cu["readonly"] is True
    o, _ = _fm(compiled, ".opencode/agents/reviewer.md")
    assert {p["action"] for p in o["permissions"]} == {"edit", "shell"}
    assert o["model"] == "anthropic/claude-opus-5-5"
    lo, _ = _fm(compiled, ".opencode/agents/explorer-local.md")
    assert lo["model"] == "vllm/qwen3-coder"


def test_mcp_env_syntax_per_harness(compiled: Path):
    claude = _json(compiled, ".mcp.json")["mcpServers"]
    assert claude["brain"] == {"command": "brain", "args": ["mcp"]}
    assert claude["github"]["headers"]["Authorization"] == "Bearer ${GITHUB_TOKEN}"
    assert claude["postgres-readonly"]["env"]["DATABASE_URL"] == "${READONLY_DATABASE_URL}"
    cursor = _json(compiled, ".cursor/mcp.json")["mcpServers"]
    assert cursor["postgres-readonly"]["env"]["DATABASE_URL"] == "${env:READONLY_DATABASE_URL}"
    oc = _json(compiled, "opencode.json")["mcp"]
    assert oc["postgres-readonly"]["environment"]["DATABASE_URL"] == "{env:READONLY_DATABASE_URL}"
    assert oc["github"]["type"] == "remote"
    codex = _toml(compiled, ".codex/config.toml")["mcp_servers"]
    assert codex["github"]["bearer_token_env_var"] == "GITHUB_TOKEN"
    assert codex["github"]["disabled_tools"] == ["delete_repository"]
    assert codex["postgres-readonly"]["env_vars"] == ["READONLY_DATABASE_URL"]
    gem = _json(compiled, ".gemini/settings.json")
    assert gem["mcpServers"]["github"]["httpUrl"].startswith("https://")
    assert gem["mcpServers"]["github"]["excludeTools"] == ["delete_repository"]
    assert _json(compiled, ".claude/settings.json")["permissions"]["deny"][0] == "mcp__github__delete_repository"


def test_hooks_point_every_harness_at_one_runtime(compiled: Path):
    claude = _json(compiled, ".claude/settings.json")["hooks"]
    codex = _json(compiled, ".codex/hooks.json")["hooks"]
    gemini = _json(compiled, ".gemini/settings.json")["hooks"]
    cursor = _json(compiled, ".cursor/hooks.json")
    assert {"PreToolUse", "UserPromptSubmit", "SessionStart", "PostToolUse", "Stop", "SessionEnd"} <= set(claude)
    assert {"PreToolUse", "UserPromptSubmit", "SessionStart"} <= set(codex)
    assert {"BeforeTool", "BeforeAgent", "SessionStart", "AfterTool", "AfterAgent"} <= set(gemini)
    assert cursor["version"] == 1 and {"preToolUse", "beforeSubmitPrompt", "sessionStart"} <= set(cursor["hooks"])
    assert gemini["BeforeTool"][0]["hooks"][0]["timeout"] >= 1000  # milliseconds
    assert claude["PreToolUse"][0]["hooks"][0]["timeout"] < 1000  # seconds
    assert cursor["hooks"]["preToolUse"][0]["failClosed"] is True
    for cmd in (
        claude["PreToolUse"][0]["hooks"][0]["command"],
        codex["PreToolUse"][0]["hooks"][0]["command"],
        gemini["BeforeTool"][0]["hooks"][0]["command"],
        cursor["hooks"]["preToolUse"][0]["command"],
    ):
        assert ".brain/runtime/brain_hook.py" in cmd and "--event pre_tool" in cmd
    plugin = (compiled / ".opencode/plugins/enterprise-brain.js").read_text()
    assert "tool.execute.before" in plugin and "--harness" in plugin


def test_default_model_everywhere(compiled: Path):
    assert _json(compiled, ".claude/settings.json")["model"] == "sonnet"
    assert _toml(compiled, ".codex/config.toml")["model"] == "gpt-6.2-sol"
    assert _json(compiled, ".gemini/settings.json")["model"]["name"] == "gemini-3-pro-preview"
    assert _json(compiled, "opencode.json")["model"] == "anthropic/claude-sonnet-5-5"


def test_gateway_aliases(compiled: Path):
    cfg = yaml.safe_load((compiled / ".brain/runtime/gateway/litellm.config.yaml").read_text())
    names = {m["model_name"]: m["litellm_params"] for m in cfg["model_list"]}
    assert names["local"]["api_base"] == "http://vllm.internal:8000/v1"
    assert names["smart"]["model"] == "anthropic/claude-sonnet-5-5"


def test_swapping_a_model_is_one_line(platform: Path):
    """The core promise: change the vendor for a role in one place."""
    org = platform.parent / "acme-org" / ".brain" / "brain.yaml"
    org.write_text(org.read_text().replace("codex: gpt-6.2-sol\n", "codex: gpt-7-sol\n", 1))
    result = compiler.build(loader.load(platform))
    assert b'model = "gpt-7-sol"' in result.files[".codex/config.toml"].content


def test_report_flags_lossy_mappings(platform: Path):
    result = compiler.build(loader.load(platform))
    degraded = {(r.target, r.item) for r in result.rows if r.status != "ok"}
    assert ("codex", "agent reviewer") in degraded  # tool scope advisory on Codex
    assert ("cursor", "models.default") in degraded
    assert ("claude", "agent reviewer") not in degraded  # Claude enforces tool allowlists natively


def test_single_target_build(platform: Path):
    result = compiler.build(loader.load(platform), ["codex"])
    assert "AGENTS.md" in result.files and ".codex/config.toml" in result.files
    assert ".claude/settings.json" not in result.files
