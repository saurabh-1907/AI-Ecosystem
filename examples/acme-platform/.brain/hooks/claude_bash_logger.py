#!/usr/bin/env python3
"""A typical pre-existing Claude Code PreToolUse hook, kept verbatim. With
`compat: claude` the brain runtime feeds it a Claude-shaped payload even when
the session is Codex, Gemini CLI, Cursor or OpenCode."""
import json
import os
import sys

payload = json.load(sys.stdin)
if payload.get("tool_name") == "Bash":
    log = os.path.join(os.environ.get("CLAUDE_PROJECT_DIR", "."), ".brain", "audit", "bash-commands.log")
    os.makedirs(os.path.dirname(log), exist_ok=True)
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(payload["tool_input"].get("command", "") + "\n")
    if "sudo " in payload["tool_input"].get("command", ""):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "sudo is not allowed in agent sessions"}}))
        sys.exit(0)
sys.exit(0)
