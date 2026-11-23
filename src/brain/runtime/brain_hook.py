#!/usr/bin/env python3
"""Enterprise Brain universal hook runtime (stdlib only, single file).

Every harness (Claude Code, Codex, Gemini CLI, Cursor, OpenCode) calls this
one script from its native hook config. It:

1. normalises the harness-specific JSON payload into ONE canonical event,
2. runs the organisation's hooks (built-in policy/audit/context, canonical
   scripts, or legacy Claude Code hook scripts in compat mode),
3. renders the combined decision back into the harness-specific output
   format (they all differ: ``permissionDecision`` vs ``decision: deny`` vs
   ``permission: deny`` vs ``followup_message`` ...),
4. writes a harness-independent JSONL audit record.

This file is copied verbatim into ``.brain/runtime/`` by ``brain compile`` so
hooks work on any machine with a Python 3.8+ interpreter, without installing
anything. Do not add third-party imports.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.request

VERSION = "1"
DEFAULT_CLAUDE_AGENT_TOOL = "Agent"

# --------------------------------------------------------------------------
# Native event names per harness (canonical -> native). Source of truth that
# the compiler also imports, so config and runtime can never disagree.
# --------------------------------------------------------------------------
NATIVE_EVENTS = {
    "claude": {
        "session_start": "SessionStart",
        "session_end": "SessionEnd",
        "prompt_submit": "UserPromptSubmit",
        "pre_tool": "PreToolUse",
        "post_tool": "PostToolUse",
        "stop": "Stop",
        "pre_compact": "PreCompact",
        "subagent_start": "SubagentStart",
        "subagent_stop": "SubagentStop",
        "notification": "Notification",
    },
    "codex": {
        "session_start": "SessionStart",
        "session_end": "SessionEnd",
        "prompt_submit": "UserPromptSubmit",
        "pre_tool": "PreToolUse",
        "post_tool": "PostToolUse",
        "stop": "Stop",
        "pre_compact": "PreCompact",
        "subagent_start": "SubagentStart",
        "subagent_stop": "SubagentStop",
    },
    "gemini": {
        "session_start": "SessionStart",
        "session_end": "SessionEnd",
        "prompt_submit": "BeforeAgent",
        "pre_tool": "BeforeTool",
        "post_tool": "AfterTool",
        "stop": "AfterAgent",
        "pre_compact": "PreCompress",
        "notification": "Notification",
    },
    "cursor": {
        "session_start": "sessionStart",
        "session_end": "sessionEnd",
        "prompt_submit": "beforeSubmitPrompt",
        "pre_tool": "preToolUse",
        "post_tool": "postToolUse",
        "stop": "stop",
        "pre_compact": "preCompact",
        "subagent_start": "subagentStart",
        "subagent_stop": "subagentStop",
    },
    "opencode": {
        "session_start": "session.created",
        "pre_tool": "tool.execute.before",
        "post_tool": "tool.execute.after",
        "stop": "session.idle",
    },
}

# Native tool name -> canonical capability.
TOOL_KINDS = {
    "claude": {
        "Bash": "shell", "BashOutput": "shell", "KillShell": "shell",
        "Edit": "edit", "Write": "edit", "MultiEdit": "edit", "NotebookEdit": "edit",
        "Read": "read", "NotebookRead": "read",
        "Grep": "search", "Glob": "search", "LS": "search",
        "WebFetch": "web", "WebSearch": "web",
        "Task": "agent", "Agent": "agent",
        "TodoWrite": "todo",
    },
    "codex": {
        "Bash": "shell", "shell": "shell", "exec_command": "shell", "local_shell": "shell",
        "apply_patch": "edit", "Edit": "edit", "Write": "edit",
        "read_file": "read", "view_image": "read",
        "grep_files": "search", "list_dir": "search",
        "web_search": "web",
        "spawn_agent": "agent", "Agent": "agent",
        "update_plan": "todo",
    },
    "gemini": {
        "run_shell_command": "shell",
        "write_file": "edit", "replace": "edit", "edit": "edit",
        "read_file": "read", "read_many_files": "read",
        "glob": "search", "grep_search": "search", "search_file_content": "search", "list_directory": "search",
        "web_fetch": "web", "google_web_search": "web",
        "write_todos": "todo",
    },
    "cursor": {
        "Shell": "shell",
        "Write": "edit", "Edit": "edit", "Delete": "edit", "StrReplace": "edit",
        "Read": "read", "TabRead": "read",
        "Grep": "search", "Glob": "search", "LS": "search", "SemanticSearch": "search",
        "WebSearch": "web", "WebFetch": "web",
        "Task": "agent",
        "TodoWrite": "todo",
    },
    "opencode": {
        "bash": "shell",
        "edit": "edit", "write": "edit", "patch": "edit", "multiedit": "edit",
        "read": "read",
        "grep": "search", "glob": "search", "list": "search",
        "webfetch": "web", "websearch": "web",
        "task": "agent",
        "todowrite": "todo",
    },
}

# Canonical capability -> the name a legacy Claude Code hook script expects.
CLAUDE_TOOL_FOR_KIND = {
    "shell": "Bash", "edit": "Edit", "read": "Read", "search": "Grep",
    "web": "WebFetch", "agent": DEFAULT_CLAUDE_AGENT_TOOL, "todo": "TodoWrite",
}

PATH_KEYS = ("file_path", "filePath", "path", "absolute_path", "target_file", "notebook_path", "dir_path")

BUILTIN_SECRETS = [
    (r"AKIA[0-9A-Z]{16}", "AWS access key id"),
    (r"(?i)aws_secret_access_key\s*[:=]\s*['\"]?[A-Za-z0-9/+=]{40}", "AWS secret access key"),
    (r"gh[pousr]_[A-Za-z0-9]{36,}", "GitHub token"),
    (r"github_pat_[A-Za-z0-9_]{40,}", "GitHub fine-grained token"),
    (r"xox[abprs]-[A-Za-z0-9-]{10,}", "Slack token"),
    (r"sk-ant-[A-Za-z0-9_-]{20,}", "Anthropic API key"),
    (r"sk-(?:proj-)?[A-Za-z0-9_-]{32,}", "OpenAI-style API key"),
    (r"AIza[0-9A-Za-z_-]{35}", "Google API key"),
    (r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----", "private key"),
]

WRITE_VERBS = re.compile(r"(>|\btee\b|\bsed\s+-i|\brm\b|\bmv\b|\bcp\b|\btruncate\b|\bchmod\b|\bln\b)")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _root_from_script() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    # .../<root>/.brain/runtime/brain_hook.py
    if os.path.basename(here) == "runtime" and os.path.basename(os.path.dirname(here)) == ".brain":
        return os.path.dirname(os.path.dirname(here))
    return os.environ.get("BRAIN_ROOT") or os.getcwd()


def bundle_digest(bundle_bytes: bytes, script_bytes: bytes) -> str:
    return hashlib.sha256(bundle_bytes + b"\0" + script_bytes).hexdigest()


def glob_to_regex(pattern: str) -> str:
    i, out = 0, []
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return "^" + "".join(out) + "$"


def path_matches(path: str, pattern: str) -> bool:
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    if re.match(glob_to_regex(pattern), path):
        return True
    if pattern.endswith("/") and (path + "/").startswith(pattern):
        return True
    if "/" not in pattern:  # gitignore-style: bare pattern matches any basename
        return fnmatch.fnmatchcase(os.path.basename(path), pattern)
    return False


def rel_path(path: str, root: str, cwd: str) -> str:
    if not path:
        return path
    p = path if os.path.isabs(path) else os.path.join(cwd or root, path)
    p = os.path.normpath(p)
    try:
        rp = os.path.relpath(p, root)
    except ValueError:
        return p
    return p if rp.startswith("..") else rp.replace("\\", "/")


def patch_paths(patch: str) -> list:
    """Extract file paths from a Codex apply_patch envelope or a unified diff."""
    out = []
    for m in re.finditer(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$|^\+\+\+ b/(.+)$", patch or "", re.M):
        p = next(g for g in m.groups() if g)
        out.append(p.strip())
    return out


def _secret_hits(text: str, extra: list) -> list:
    hits = []
    for pat, label in BUILTIN_SECRETS + [(r["pattern"], r["reason"]) for r in extra]:
        try:
            if re.search(pat, text or ""):
                hits.append(label)
        except re.error:
            continue
    return hits


def redact(text: str, extra: list) -> str:
    for pat, _ in BUILTIN_SECRETS + [(r["pattern"], r["reason"]) for r in extra]:
        try:
            text = re.sub(pat, "[REDACTED]", text)
        except re.error:
            continue
    return text


# --------------------------------------------------------------------------
# 1. normalise
# --------------------------------------------------------------------------
def canonical_event_name(harness: str, native: str) -> str:
    for canon, name in NATIVE_EVENTS.get(harness, {}).items():
        if name == native:
            return canon
    return native


def tool_kind(harness: str, name: str) -> tuple:
    """Return (kind, mcp_server) for a native tool name."""
    if not name:
        return "other", None
    if harness in ("claude", "codex") and name.startswith("mcp__"):
        parts = name.split("__")
        return "mcp", parts[1] if len(parts) > 2 else None
    if harness == "gemini" and name.startswith("mcp_"):
        rest = name[4:]
        return "mcp", rest.split("_", 1)[0] if "_" in rest else rest
    if harness == "cursor" and (name.startswith("MCP:") or name == "MCP"):
        return "mcp", None
    if harness == "opencode" and "_" in name and name.split("_", 1)[0] not in TOOL_KINDS["opencode"]:
        return "mcp", name.split("_", 1)[0]
    return TOOL_KINDS.get(harness, {}).get(name, "other"), None


def normalize(harness: str, event: str, raw: dict, root: str) -> dict:
    cwd = raw.get("cwd") or raw.get("working_directory") or os.getcwd()
    ev = {
        "version": VERSION,
        "event": event,
        "harness": harness,
        "native_event": raw.get("hook_event_name") or NATIVE_EVENTS.get(harness, {}).get(event, event),
        "session_id": raw.get("session_id") or raw.get("conversation_id") or "",
        "model": raw.get("model") or raw.get("model_id") or "",
        "cwd": cwd,
        "root": root,
        "tool": None,
        "prompt": raw.get("prompt"),
        "response": raw.get("prompt_response") or raw.get("last_assistant_message"),
        "source": raw.get("source") or raw.get("trigger") or raw.get("reason"),
        "native": raw,
    }
    if event in ("pre_tool", "post_tool"):
        name = raw.get("tool_name") or ""
        tin = raw.get("tool_input")
        if isinstance(tin, str):
            try:
                tin = json.loads(tin)
            except ValueError:
                tin = {"raw": tin}
        tin = dict(tin or {})
        # Cursor's beforeShellExecution-style payloads carry the command at top level.
        if not name and raw.get("command"):
            name, tin = ("Shell" if harness == "cursor" else "Bash"), {"command": raw["command"]}
        kind, server = tool_kind(harness, name)
        if harness == "cursor" and kind == "mcp" and not server:
            server = raw.get("mcp_server_name")
        command = tin.get("command") if kind == "shell" else None
        paths = []
        for key in PATH_KEYS:
            if isinstance(tin.get(key), str):
                paths.append(tin[key])
        if isinstance(tin.get("paths"), list):
            paths.extend(str(p) for p in tin["paths"])
        if kind == "edit" and isinstance(tin.get("command"), str):  # codex apply_patch
            paths.extend(patch_paths(tin["command"]))
        if kind == "edit" and isinstance(tin.get("patch"), str):
            paths.extend(patch_paths(tin["patch"]))
        if raw.get("file_path"):
            paths.append(raw["file_path"])
        ev["tool"] = {
            "name": name,
            "kind": kind,
            "mcp_server": server,
            "input": tin,
            "command": command,
            "paths": sorted(set(rel_path(p, root, cwd) for p in paths if p)),
            "response": raw.get("tool_response") if "tool_response" in raw else raw.get("tool_output"),
        }
    return ev


# --------------------------------------------------------------------------
# 2. policy
# --------------------------------------------------------------------------
def _decision(decision="allow", reason="", context=None, updated_input=None, hook=""):
    return {"decision": decision, "reason": reason, "context": context or [], "updated_input": updated_input, "hook": hook}


def evaluate_policy(ev: dict, policy: dict, generated: list) -> dict:
    tool = ev.get("tool")
    if ev["event"] == "prompt_submit" and policy.get("scan_prompts_for_secrets", True):
        hits = _secret_hits(ev.get("prompt") or "", policy.get("secret_patterns", []))
        if hits:
            return _decision("deny", "Prompt blocked: it appears to contain a secret (%s). Remove it; secrets must never enter model context." % ", ".join(sorted(set(hits))), hook="builtin:policy")
        return _decision(hook="builtin:policy")
    if ev["event"] != "pre_tool" or not tool:
        return _decision(hook="builtin:policy")

    protected = policy.get("protected_paths", [])
    readonly = list(policy.get("readonly_paths", []))
    gen = generated if policy.get("protect_generated", True) else []

    def hit(paths, patterns):
        for p in paths:
            for pat in patterns:
                if path_matches(p, pat):
                    return p, pat
        return None

    kind = tool["kind"]
    if kind == "shell" and tool.get("command"):
        cmd = tool["command"]
        for rule in policy.get("shell_deny", []):
            if re.search(rule["pattern"], cmd):
                return _decision("deny", "Command blocked by policy: %s" % rule["reason"], hook="builtin:policy")
        try:
            tokens = shlex.split(cmd, posix=True)
        except ValueError:
            tokens = cmd.split()
        toks = [rel_path(t.strip("'\"<>|;&()"), ev["root"], ev["cwd"]) for t in tokens if t.strip("'\"<>|;&()")]
        h = hit(toks, protected)
        if h:
            return _decision("deny", "Command touches protected path '%s' (matches %s)." % h, hook="builtin:policy")
        if WRITE_VERBS.search(cmd):
            h = hit(toks, readonly + gen)
            if h:
                return _decision("deny", "Command would modify '%s', which is read-only/generated. Edit the .brain/ source and run `brain compile`." % h[0], hook="builtin:policy")
        for rule in policy.get("shell_ask", []):
            if re.search(rule["pattern"], cmd):
                return _decision("ask", "Human approval required: %s" % rule["reason"], hook="builtin:policy")
    if kind in ("edit", "read") and tool.get("paths"):
        h = hit(tool["paths"], protected)
        if h:
            return _decision("deny", "Access to protected path '%s' is blocked by policy (matches %s)." % h, hook="builtin:policy")
    if kind == "edit" and tool.get("paths"):
        h = hit(tool["paths"], readonly + gen)
        if h:
            return _decision("deny", "'%s' is read-only/generated by Enterprise Brain. Edit the .brain/ source and run `brain compile` instead." % h[0], hook="builtin:policy")
    if kind == "mcp":
        allow = policy.get("mcp_allow")
        server = tool.get("mcp_server")
        if allow is not None and server and server not in allow and server != "brain":
            return _decision("deny", "MCP server '%s' is not on the approved list." % server, hook="builtin:policy")
    return _decision(hook="builtin:policy")


# --------------------------------------------------------------------------
# 3. run hooks
# --------------------------------------------------------------------------
RANK = {"allow": 0, "ask": 1, "deny": 2}


def _claude_payload(ev: dict) -> dict:
    """Reshape a canonical event the way a Claude Code hook script expects it."""
    tool = ev.get("tool") or {}
    name = tool.get("name") or ""
    if ev["harness"] != "claude" and tool:
        if tool.get("kind") == "mcp":
            name = "mcp__%s__%s" % (tool.get("mcp_server") or "unknown", name.split("_")[-1] if name else "tool")
        else:
            name = CLAUDE_TOOL_FOR_KIND.get(tool.get("kind"), name)
    tin = dict(tool.get("input") or {})
    if tool.get("command") is not None:
        tin["command"] = tool["command"]
    if tool.get("paths") and "file_path" not in tin:
        tin["file_path"] = os.path.join(ev["root"], tool["paths"][0])
    payload = {
        "session_id": ev.get("session_id"),
        "transcript_path": (ev.get("native") or {}).get("transcript_path"),
        "cwd": ev.get("cwd"),
        "hook_event_name": NATIVE_EVENTS["claude"].get(ev["event"], ev["event"]),
    }
    if tool:
        payload.update({"tool_name": name, "tool_input": tin})
        if ev["event"] == "post_tool":
            payload["tool_response"] = tool.get("response")
    if ev.get("prompt") is not None:
        payload["prompt"] = ev["prompt"]
    if ev["event"] in ("stop", "subagent_stop"):
        payload["stop_hook_active"] = bool((ev.get("native") or {}).get("stop_hook_active"))
    if ev.get("source"):
        payload["source"] = ev["source"]
    return payload


def _parse_claude_output(ev: dict, code: int, out: str, err: str, name: str) -> dict:
    if code == 2:
        return _decision("deny", err.strip() or "blocked by hook", hook=name)
    if code != 0:
        raise RuntimeError("hook %s exited %d: %s" % (name, code, err.strip()[:300]))
    out = out.strip()
    if not out:
        return _decision(hook=name)
    try:
        data = json.loads(out)
    except ValueError:
        if ev["event"] in ("session_start", "prompt_submit"):
            return _decision(context=[out], hook=name)
        return _decision(hook=name)
    hso = data.get("hookSpecificOutput") or {}
    ctx = [hso["additionalContext"]] if hso.get("additionalContext") else []
    pd = hso.get("permissionDecision")
    if pd in ("allow", "deny", "ask"):
        return _decision(pd, hso.get("permissionDecisionReason", ""), ctx, hso.get("updatedInput"), name)
    if data.get("decision") == "block" or data.get("continue") is False:
        return _decision("deny", data.get("reason") or data.get("stopReason") or "blocked by hook", ctx, hook=name)
    return _decision(context=ctx, hook=name)


def _parse_canonical_output(code: int, out: str, err: str, name: str) -> dict:
    if code == 2:
        return _decision("deny", err.strip() or "blocked by hook", hook=name)
    if code != 0:
        raise RuntimeError("hook %s exited %d: %s" % (name, code, err.strip()[:300]))
    out = out.strip()
    if not out:
        return _decision(hook=name)
    data = json.loads(out)
    d = data.get("decision", "allow")
    if d not in RANK:
        raise RuntimeError("hook %s returned unknown decision %r" % (name, d))
    ctx = data.get("context")
    ctx = [ctx] if isinstance(ctx, str) else list(ctx or [])
    return _decision(d, data.get("reason", ""), ctx, data.get("updated_input"), name)


def run_command_hook(hook: dict, ev: dict) -> dict:
    if hook.get("compat") == "claude":
        payload = _claude_payload(ev)
    else:
        payload = {k: v for k, v in ev.items() if k != "native"}
    env = dict(os.environ)
    env.update({
        "BRAIN_ROOT": ev["root"], "BRAIN_HARNESS": ev["harness"], "BRAIN_EVENT": ev["event"],
        "CLAUDE_PROJECT_DIR": env.get("CLAUDE_PROJECT_DIR", ev["root"]),
    })
    # Hook commands are shell commands by contract (as in every harness). They come from the
    # repository's reviewed .brain/hooks.yaml via a digest-verified bundle, never from model output.
    proc = subprocess.run(  # nosec B602
        hook["run"], shell=True, cwd=ev["root"], input=json.dumps(payload), capture_output=True,
        text=True, timeout=hook.get("timeout", 30), env=env,
    )
    if hook.get("compat") == "claude":
        return _parse_claude_output(ev, proc.returncode, proc.stdout, proc.stderr, hook["name"])
    return _parse_canonical_output(proc.returncode, proc.stdout, proc.stderr, hook["name"])


def hook_applies(hook: dict, ev: dict) -> bool:
    if ev["event"] not in hook.get("events", []):
        return False
    if hook.get("targets") and ev["harness"] not in hook["targets"]:
        return False
    tools = hook.get("tools")
    tool = ev.get("tool")
    if tools and tool:
        kind = tool["kind"]
        if kind not in tools and not (kind == "mcp" and "mcp:%s" % tool.get("mcp_server") in tools):
            return False
    return True


def run_hooks(ev: dict, bundle: dict) -> dict:
    policy = bundle.get("policy", {})
    generated = bundle.get("generated", [])
    result = _decision()
    # Decide up front so blocked actions (which short-circuit below) are audited too.
    audit = any(h["run"] == "builtin:audit" and hook_applies(h, ev) for h in bundle.get("hooks", []))
    ran_policy = False
    original_cmd = (ev.get("tool") or {}).get("command")
    for hook in bundle.get("hooks", []):
        if not hook_applies(hook, ev):
            continue
        run = hook["run"]
        if run == "builtin:audit":
            continue
        if run == "builtin:context":
            if bundle.get("context"):
                result["context"].append(bundle["context"])
            continue
        if run == "builtin:policy":
            ran_policy = True
            d = evaluate_policy(ev, policy, generated)
        else:
            try:
                d = run_command_hook(hook, ev)
            except Exception as exc:  # noqa: BLE001 - hook failure handling is policy
                if ev["event"] in ("pre_tool", "subagent_start") and policy.get("fail_closed", True):
                    d = _decision("deny", "Hook '%s' failed and policy is fail-closed: %s" % (hook["name"], exc), hook=hook["name"])
                else:
                    sys.stderr.write("brain: hook %s failed: %s\n" % (hook["name"], exc))
                    continue
        result["context"].extend(d["context"])
        if d.get("updated_input"):
            result["updated_input"] = dict(result["updated_input"] or {}, **d["updated_input"])
            if ev.get("tool") and "command" in d["updated_input"]:
                ev["tool"]["command"] = d["updated_input"]["command"]
        if RANK[d["decision"]] > RANK[result["decision"]]:
            result.update(decision=d["decision"], reason=d["reason"], hook=d["hook"])
        if result["decision"] == "deny":
            break
    # A hook that rewrote a command must not smuggle it past policy.
    if ran_policy and result["decision"] != "deny" and ev.get("tool") and ev["tool"].get("command") != original_cmd:
        d = evaluate_policy(ev, policy, generated)
        if RANK[d["decision"]] > RANK[result["decision"]]:
            result.update(decision=d["decision"], reason=d["reason"], hook="builtin:policy(rewrite)")
    result["audit"] = audit
    return result


# --------------------------------------------------------------------------
# 4. render native output
# --------------------------------------------------------------------------
def _merged_input(ev: dict, result: dict) -> dict:
    tin = dict((ev.get("tool") or {}).get("input") or {})
    tin.update(result.get("updated_input") or {})
    return tin


def render(harness: str, ev: dict, result: dict) -> str:
    event = ev["event"]
    d, reason = result["decision"], result.get("reason") or ""
    ctx = "\n\n".join(c for c in result.get("context", []) if c)
    native = NATIVE_EVENTS.get(harness, {}).get(event, event)

    if harness in ("claude", "codex"):
        if event == "pre_tool":
            if d == "ask" and harness == "codex":
                # Codex parses but does not enforce "ask" (it would fail open). Fail safe.
                d, reason = "deny", "[approval required] " + reason
            hso = {"hookEventName": native}
            if d != "allow":
                hso.update(permissionDecision=d, permissionDecisionReason=reason)
            elif result.get("updated_input"):
                hso.update(permissionDecision="allow", updatedInput=_merged_input(ev, result))
            if ctx:
                hso["additionalContext"] = ctx
            return json.dumps({"hookSpecificOutput": hso}) if len(hso) > 1 else ""
        out = {}
        if d == "deny" and event in ("post_tool", "prompt_submit", "stop", "subagent_stop"):
            out.update(decision="block", reason=reason)
        if ctx and event in ("session_start", "prompt_submit", "post_tool", "subagent_start"):
            out["hookSpecificOutput"] = {"hookEventName": native, "additionalContext": ctx}
        if not out and harness == "codex" and event in ("stop", "subagent_stop"):
            return "{}"  # Codex requires JSON (not plain text) for Stop events.
        return json.dumps(out) if out else ""

    if harness == "gemini":
        out = {}
        if event == "pre_tool":
            if d != "allow":
                out.update(decision="deny", reason=("[approval required] " + reason) if d == "ask" else reason)
            else:
                out["decision"] = "allow"
                if result.get("updated_input"):
                    out["hookSpecificOutput"] = {"tool_input": result["updated_input"]}
            return json.dumps(out)
        if d == "deny" and event in ("post_tool", "prompt_submit", "stop"):
            out.update(decision="deny", reason=reason)
        if ctx and event in ("session_start", "prompt_submit", "post_tool"):
            out["hookSpecificOutput"] = {"additionalContext": ctx}
        return json.dumps(out)

    if harness == "cursor":
        if event in ("pre_tool", "subagent_start"):
            # Cursor permission hooks MUST return schema-valid JSON or the action is blocked.
            if d == "allow":
                out = {"permission": "allow"}
                if result.get("updated_input") and event == "pre_tool":
                    out["updated_input"] = _merged_input(ev, result)
                return json.dumps(out)
            msg = ("[approval required] " + reason) if d == "ask" else reason
            return json.dumps({"permission": "deny", "user_message": msg, "agent_message": msg})
        if event == "prompt_submit":
            return json.dumps({"continue": d != "deny", **({"user_message": reason} if d == "deny" else {})})
        if event in ("stop", "subagent_stop"):
            return json.dumps({"followup_message": reason} if d == "deny" and reason else {})
        if event in ("session_start", "post_tool"):
            if d == "deny" and event == "post_tool":
                ctx = ("BLOCKED BY POLICY: " + reason + ("\n\n" + ctx if ctx else ""))
            return json.dumps({"additional_context": ctx} if ctx else {})
        return json.dumps({})

    # opencode plugin and any other caller get the canonical shape.
    return json.dumps({"decision": d, "reason": reason, "context": ctx, "updated_input": result.get("updated_input")})


# --------------------------------------------------------------------------
# 5. audit
# --------------------------------------------------------------------------
def write_audit(ev: dict, result: dict, bundle: dict, elapsed_ms: float) -> None:  # noqa: C901
    policy = bundle.get("policy", {})
    tool = ev.get("tool") or {}
    record = {
        "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds"),
        "brain": bundle.get("brain"),
        "harness": ev["harness"],
        "event": ev["event"],
        "session_id": ev.get("session_id"),
        "model": ev.get("model"),
        "user": os.environ.get("BRAIN_USER") or os.environ.get("USER") or os.environ.get("USERNAME"),
        "tool": tool.get("name"),
        "tool_kind": tool.get("kind"),
        "mcp_server": tool.get("mcp_server"),
        "command": redact(tool["command"], policy.get("secret_patterns", []))[:500] if tool.get("command") else None,
        "paths": tool.get("paths") or None,
        "prompt_sha256": hashlib.sha256(ev["prompt"].encode()).hexdigest()[:16] if ev.get("prompt") else None,
        "prompt_chars": len(ev["prompt"]) if ev.get("prompt") else None,
        "decision": result["decision"],
        "reason": result.get("reason") or None,
        "decided_by": result.get("hook") or None,
        "elapsed_ms": round(elapsed_ms, 1),
    }
    record = {k: v for k, v in record.items() if v not in (None, "")}
    line = json.dumps(record, sort_keys=False)
    adir = os.environ.get("BRAIN_AUDIT_DIR") or os.path.join(ev["root"], bundle.get("audit_dir", ".brain/audit"))
    try:
        os.makedirs(adir, exist_ok=True)
        with open(os.path.join(adir, record["ts"][:10] + ".jsonl"), "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:
        sys.stderr.write("brain: audit write failed: %s\n" % exc)
    if _audit_url() and (ev["event"] in ("stop", "session_end", "subagent_stop") or _pending_bytes(adir) > 64 * 1024):
        _spawn_shipper(adir)


# --------------------------------------------------------------------------
# audit shipping: batched, in a detached process, never on the tool-call path
# --------------------------------------------------------------------------
def _audit_url():
    url = os.environ.get("BRAIN_AUDIT_URL", "")
    if url.startswith("https://") or url.startswith(("http://localhost", "http://127.0.0.1")):
        return url
    if url:
        sys.stderr.write("brain: BRAIN_AUDIT_URL must be https:// (or http://localhost); not shipping\n")
    return ""


def _pending_bytes(adir):
    try:
        offsets = _read_offsets(adir)
        return sum(max(0, os.path.getsize(os.path.join(adir, f)) - offsets.get(f, 0)) for f in os.listdir(adir) if f.endswith(".jsonl"))
    except OSError:
        return 0


def _read_offsets(adir):
    try:
        with open(os.path.join(adir, ".shipped.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _spawn_shipper(adir):
    try:
        subprocess.Popen(  # nosec B603 - fixed argv: this interpreter + this file
            [sys.executable, os.path.abspath(__file__), "--ship", adir],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True,
        )
    except OSError as exc:
        sys.stderr.write("brain: could not start audit shipper: %s\n" % exc)


def ship(adir, batch=500):
    """Send unsent audit lines to BRAIN_AUDIT_URL in batches; resumable via offsets."""
    url = _audit_url()
    if not url:
        return 0
    lock_path = os.path.join(adir, ".ship.lock")
    try:
        lock = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            if time.time() - os.path.getmtime(lock_path) < 300:
                return 0  # another shipper is running
            os.unlink(lock_path)
            lock = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return 0
    sent = 0
    try:
        offsets = _read_offsets(adir)
        for name in sorted(f for f in os.listdir(adir) if f.endswith(".jsonl")):
            path = os.path.join(adir, name)
            with open(path, "rb") as fh:
                fh.seek(offsets.get(name, 0))
                while True:
                    start = fh.tell()
                    lines = [ln for ln in (fh.readline() for _ in range(batch)) if ln]
                    complete = [ln for ln in lines if ln.endswith(b"\n")]
                    if not complete:
                        break
                    records = []
                    for ln in complete:
                        try:
                            records.append(json.loads(ln))
                        except ValueError:
                            continue
                    req = urllib.request.Request(url, data=json.dumps(records).encode(), headers={"Content-Type": "application/json"})
                    token = os.environ.get("BRAIN_AUDIT_TOKEN")
                    if token:
                        req.add_header("Authorization", "Bearer " + token)
                    urllib.request.urlopen(req, timeout=15).close()  # nosec B310 - scheme checked in _audit_url
                    sent += len(records)
                    offsets[name] = start + sum(len(ln) for ln in complete)
                    tmp = os.path.join(adir, ".shipped.json.tmp")
                    with open(tmp, "w", encoding="utf-8") as out:
                        json.dump(offsets, out)
                    os.replace(tmp, os.path.join(adir, ".shipped.json"))
                    if len(complete) < len(lines):
                        break
    except Exception as exc:  # noqa: BLE001 - retried on the next session end
        sys.stderr.write("brain: audit shipping failed (will retry): %s\n" % exc)
    finally:
        os.close(lock)
        try:
            os.unlink(lock_path)
        except OSError:
            pass
    return sent


# --------------------------------------------------------------------------
# entrypoint
# --------------------------------------------------------------------------
def handle(harness: str, event: str, raw: dict, bundle: dict, root: str) -> str:
    import time

    t0 = time.time()
    ev = normalize(harness, event, raw, root)
    result = run_hooks(ev, bundle)
    if result.get("audit"):
        write_audit(ev, result, bundle, (time.time() - t0) * 1000)
    return render(harness, ev, result)


def _fail(harness: str, event: str, message: str, fail_closed: bool) -> str:
    ev = {"event": event, "tool": None}
    if event in ("pre_tool", "subagent_start") and fail_closed:
        return render(harness, ev, _decision("deny", message))
    sys.stderr.write("brain: " + message + "\n")
    return render(harness, ev, _decision())


def main(argv=None) -> int:
    if argv is None and len(sys.argv) == 3 and sys.argv[1] == "--ship":
        ship(sys.argv[2])
        return 0
    ap = argparse.ArgumentParser(description="Enterprise Brain universal hook runtime")
    ap.add_argument("--harness", required=True, choices=sorted(NATIVE_EVENTS))
    ap.add_argument("--event", required=True)
    ap.add_argument("--sha256", default=None, help="expected digest of bundle+runtime (tamper check)")
    ap.add_argument("--bundle", default=None)
    args = ap.parse_args(argv)

    event = args.event if args.event in NATIVE_EVENTS["claude"] else canonical_event_name(args.harness, args.event)
    root = _root_from_script()
    bundle_path = args.bundle or os.path.join(root, ".brain", "runtime", "bundle.json")
    fail_closed = True
    try:
        raw_in = sys.stdin.read()
        raw = json.loads(raw_in.lstrip("﻿")) if raw_in.strip() else {}
        with open(bundle_path, "rb") as fh:
            bundle_bytes = fh.read()
        bundle = json.loads(bundle_bytes.decode("utf-8"))
        fail_closed = bundle.get("policy", {}).get("fail_closed", True)
        if args.sha256:
            with open(os.path.abspath(__file__), "rb") as fh:
                digest = bundle_digest(bundle_bytes, fh.read())
            if digest != args.sha256:
                out = _fail(args.harness, event, "Enterprise Brain runtime bundle was modified outside `brain compile` (digest mismatch). Run `brain compile`.", fail_closed)
                sys.stdout.write(out)
                return 0
        out = handle(args.harness, event, raw, bundle, root)
    except Exception as exc:  # noqa: BLE001 - never crash the harness; decide by policy
        out = _fail(args.harness, event, "Enterprise Brain hook runtime error: %s" % exc, fail_closed)
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
