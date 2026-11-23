"""Migrating an existing Claude Code repo: import once, then run on every harness."""

from __future__ import annotations

import json
from pathlib import Path

from brain import compiler, loader
from brain.importers.claude import import_claude

from conftest import run_hook


def _claude_repo(root: Path) -> None:
    (root / ".claude/skills/pdf-report").mkdir(parents=True)
    (root / ".claude/skills/pdf-report/SKILL.md").write_text(
        "---\nname: pdf-report\ndescription: Build the weekly PDF report\nallowed-tools: Read, Grep, Bash(make:*)\ncontext: fork\n---\nRun make report.\n"
    )
    (root / ".claude/skills/pdf-report/render.sh").write_text("#!/bin/sh\necho render\n")
    (root / ".claude/commands").mkdir()
    (root / ".claude/commands/deploy.md").write_text("---\ndescription: Deploy a service\nargument-hint: <service>\n---\nDeploy $ARGUMENTS to staging.\n")
    (root / ".claude/agents").mkdir()
    (root / ".claude/agents/security.md").write_text("---\nname: security\ndescription: Security reviewer\ntools: Read, Grep, Glob\nmodel: opus\npermissionMode: plan\n---\nFind vulnerabilities.\n")
    (root / ".claude/hooks").mkdir()
    (root / ".claude/hooks/no_prod.py").write_text(
        "import json,sys\np=json.load(sys.stdin)\n"
        "if 'prod' in p['tool_input'].get('command',''):\n"
        "    print('production commands are blocked', file=sys.stderr); sys.exit(2)\n"
    )
    (root / ".claude/settings.json").write_text(json.dumps({
        "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_prod.py\""}]}],
                  "Notification": [{"hooks": [{"type": "command", "command": "notify-send hi"}]}]},
        "permissions": {"deny": ["Read(./.env)", "Edit(./.env)", "Bash(rm -rf:*)", "WebFetch(domain:evil.com)"]},
    }))
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "linear": {"type": "http", "url": "https://mcp.linear.app/mcp", "headers": {"Authorization": "Bearer ${LINEAR_TOKEN}"}},
        "fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]},
    }}))
    (root / "CLAUDE.md").write_text("# Team rules\n\nAlways write tests.\n")


def test_import_then_compile_everywhere(tmp_path: Path):
    _claude_repo(tmp_path)
    rep = import_claude(tmp_path, name="legacy")
    assert rep.backup and (tmp_path / rep.backup / "CLAUDE.md").is_file()
    notes = " | ".join(rep.notes)
    assert "'context'" in notes and "'permissionMode'" in notes and "WebFetch(domain:evil.com)" in notes

    brain = loader.load(tmp_path)
    assert not brain.errors, [str(e) for e in brain.errors]
    assert brain.skills["pdf-report"].allowed_tools == ["read", "search", "shell"]
    assert "render.sh" in brain.skills["pdf-report"].files
    assert brain.skills["deploy"].invocation == "user" and "$ARGUMENTS" not in brain.skills["deploy"].body
    assert brain.agents["security"].tools == ["read", "search"] and brain.agents["security"].model == "deep"
    assert brain.mcp["linear"].bearer_token_env == "LINEAR_TOKEN"
    assert ".env" in brain.policy.protected_paths
    assert any("rm\\ \\-rf" in r.pattern or "rm\\ -rf" in r.pattern for r in brain.policy.shell_deny)
    legacy = [h for h in brain.hooks if h.compat == "claude"]
    assert legacy and legacy[0].tools == ["shell"]
    assert "Always write tests." in brain.instructions[0].body

    # Hand-written Claude files are replaced only with --force (the originals live in the backup).
    result = compiler.build(brain)
    assert compiler.write(tmp_path, result).conflicts
    assert not compiler.write(tmp_path, result, force=True).conflicts
    assert (tmp_path / ".codex/agents/security.toml").is_file()
    assert (tmp_path / ".gemini/commands/deploy.toml").is_file()

    # The unchanged Claude hook now guards Gemini and Cursor too.
    for harness, tool in (("gemini", "run_shell_command"), ("cursor", "Shell"), ("codex", "Bash")):
        out = run_hook(tmp_path, harness, "pre_tool", {"tool_name": tool, "tool_input": {"command": "deploy --env prod"}})
        assert "production commands are blocked" in out, (harness, out)
        ok = run_hook(tmp_path, harness, "pre_tool", {"tool_name": tool, "tool_input": {"command": "make test"}})
        assert "production commands are blocked" not in ok
    out = run_hook(tmp_path, "gemini", "pre_tool", {"tool_name": "run_shell_command", "tool_input": {"command": "rm -rf build"}})
    assert json.loads(out)["decision"] == "deny"
