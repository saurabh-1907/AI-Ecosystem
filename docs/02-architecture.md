# Architecture: one brain, many bodies

The organisation's knowledge, rules and workflows form a single **brain** that the organisation owns. Agent harnesses (Claude Code, Codex, Gemini CLI, Cursor, OpenCode) and models (Claude, GPT, Gemini, Qwen, Llama) are interchangeable **bodies**. Swapping a body must never require rewriting the brain.

```mermaid
flowchart LR
  subgraph Source["Source of truth (git)"]
    ORG[".brain/ of acme-org<br/>org policy (locked), org skills, org memory, model profiles"]
    REPO[".brain/ of repo<br/>instructions, skills, agents, MCP, hooks, policy, memory"]
    ORG -- extends --> REPO
  end
  REPO --> C["brain compile<br/>adapters + fidelity report + lock"]
  C --> CL["Claude Code<br/>CLAUDE.md, .claude/, .mcp.json"]
  C --> CX["Codex<br/>AGENTS.md, .agents/skills, .codex/"]
  C --> GM["Gemini CLI<br/>.gemini/, .agents/skills"]
  C --> CU["Cursor<br/>.cursor/, .agents/skills"]
  C --> OC["OpenCode<br/>opencode.json, .opencode/"]
  C --> GW["Model gateway<br/>litellm.config.yaml"]
  C --> RT[".brain/runtime/<br/>brain_hook.py + bundle.json"]
  CL & CX & GM & CU & OC -- every hook event --> RT
  CL & CX & GM & CU & OC -- MCP --> MCP["brain MCP server<br/>memory, skills, policy, prompts"]
  RT --> AUD[("one audit trail<br/>JSONL / SIEM")]
  OC & CX -. base URL .-> GW --> M["Claude / GPT / Gemini /<br/>vLLM / Ollama"]
```

## Components

### 1. Canonical brain (`.brain/`)

This is plain files in git, reviewed through pull requests like any other code.

| File | Purpose | Format notes |
| --- | --- | --- |
| `brain.yaml` | name, targets, runtime, **model profiles**, `extends` | profiles map roles to per-harness model IDs |
| `instructions/*.md` | instruction fragments in filename order | `targets: [claude]` frontmatter makes a fragment an overlay for that harness |
| `skills/<name>/SKILL.md` | Agent Skills standard, plus `invocation`, `argument-hint` and canonical `allowed-tools` | extensions are compiled away; emitted skills are spec-clean |
| `agents/<name>.md` | subagents | `model:` must be a profile, never a vendor ID; `tools:` uses capabilities |
| `mcp.yaml` | MCP servers | canonical `${VAR}` syntax, `bearer_token_env`, include/exclude tools |
| `hooks.yaml` | lifecycle hooks | canonical events; `run:` is a builtin, a canonical script, or a legacy Claude script (`compat: claude`) |
| `policy.yaml` | guardrails | shell deny/ask regexes, protected and read-only paths, secret patterns, MCP allow-list, `fail_closed` |
| `memory/<kind>/*.md` | organisational memory | decision, fact, runbook, lesson, glossary; `pin: true` injects at session start |

**Canonical vocabulary**:

* Capabilities: `read`, `search`, `edit`, `shell`, `web`, `mcp[:server]`, `agent`, `todo`.
* Events: `session_start`, `session_end`, `prompt_submit`, `pre_tool`, `post_tool`, `stop`, `pre_compact`, `subagent_start`, `subagent_stop`, `notification`.

### 2. Compiler (`brain compile`)

Each harness is an adapter (`src/brain/targets/<harness>.py`) that turns the canonical model into native files.

* **Shared files are de-duplicated.** `AGENTS.md` and `.agents/skills/` are written once and read by Codex, Gemini CLI, Cursor and OpenCode. If two adapters disagree on the same path, compilation fails.
* **Fidelity report.** Every item is reported per harness as *Added*, *Check before using* (semantics degraded, for example advisory tool scope on Codex) or *Not added* (no equivalent exists). Nothing is lost silently.
* **Lock and drift.** `.brain/brain.lock.json` records the hash of every generated file.
  * `brain check` fails CI when someone hand-edits `CLAUDE.md` or `.codex/`, or forgets to recompile.
  * `brain compile` refuses to overwrite files it doesn't manage, or files that were hand-edited, unless you pass `--force`.
* **Digest-pinned hooks.** Every native hook command carries `--sha256 <digest of bundle + runtime>`. When policy changes, the native config changes too, so harnesses that fingerprint hooks (Codex, Gemini CLI) prompt for trust again. The runtime refuses to run a bundle that was modified outside the compiler, and fails closed.

### 3. Universal hook runtime (`.brain/runtime/brain_hook.py`)

This is a single file using only the standard library (Python 3.8+), copied into every repo so hooks run without installing anything. Each harness calls it with `--harness X --event Y`. It works in four steps:

1. **Normalise.** The native payload becomes a canonical event: `{event, harness, tool: {name, kind, command, paths, mcp_server, input}, prompt, ...}`. Tool names are mapped (`Bash`, `run_shell_command`, `Shell` and `bash` all become `shell`). Paths are extracted from any shape, including Codex `apply_patch` envelopes.
2. **Decide.** Hooks run in order:
   * `builtin:policy` checks shell rules, protected, read-only and generated paths, the MCP allow-list and prompt secret scanning.
   * `builtin:context` injects the skills catalogue and pinned memory.
   * `builtin:audit` records the event.
   * Canonical scripts receive canonical JSON on stdin and answer `{decision, reason, context, updated_input}`.
   * `compat: claude` scripts receive a Claude-shaped payload and their Claude-shaped output is parsed back. Existing Claude hooks therefore run unchanged under Gemini, Cursor, Codex and OpenCode.
3. **Combine.** `deny` beats `ask`, which beats `allow`. Context accumulates. If a hook rewrites a command, policy re-checks the rewritten command, so a rewrite can't smuggle past a rule.
4. **Render.** The decision is converted back to the harness's native contract:
   * Claude/Codex: `permissionDecision`
   * Gemini: `decision: deny`
   * Cursor: always schema-valid `{"permission": ...}`, because invalid output blocks the action
   * OpenCode plugin: canonical JSON
   * Unsupported `ask` becomes a fail-safe `deny` with an "approval required" reason.

**Failure policy.** With `fail_closed: true`:

* a crash, timeout, bad bundle or digest mismatch on `pre_tool` or `subagent_start` denies the action;
* the same failure on advisory events never blocks the session.

### 4. Brain MCP server (`brain mcp`)

MCP is the one surface every harness and most open-source runners share, so the brain's live capabilities are served there:

| Tool or prompt | Why |
| --- | --- |
| `memory_search`, `memory_write` | durable organisational memory, stored as reviewable Markdown, indexed with SQLite FTS5; inherited org memory included |
| `skills_list`, `skill_get` | the skills catalogue for runners with no native skill support |
| `policy_check` | lets any agent, including a bare open-weight runner, ask before acting |
| `instructions_get` | compiled instructions for runners that don't read `AGENTS.md` |
| MCP **prompts** | every user-invocable skill becomes a slash command in any MCP client |

It runs over stdio (the per-developer default) or streamable HTTP (hosted). HTTP requires a bearer token on any non-loopback interface and validates `Origin`. `--readonly` disables writes for shared deployments.

### 5. Model profiles and the gateway

Agents and defaults name **roles** (`smart`, `fast`, `deep`, `local`). `brain.yaml` maps each role to a model per harness. The `gateway` target emits a LiteLLM config that serves the same roles as aliases, so:

* moving `smart` from one vendor to another is a one-line diff;
* `local` can route regulated code to a self-hosted vLLM endpoint that never leaves the VPC;
* provider keys, budgets and rate limits live on the gateway, not on laptops.

### 6. Organisation inheritance

`extends: [../acme-org]` loads the org brain first:

* Org instructions come first.
* Org skills, agents and MCP servers are inherited. A repo may override them, with a warning.
* Hooks are concatenated.
* **Policy rules are merged and marked `locked`:**
  * a repository can add deny rules but can't remove org rules;
  * `fail_closed`, secret scanning and generated-file protection are OR-ed;
  * MCP allow-lists are intersected.

## Life of a tool call

```mermaid
sequenceDiagram
  participant M as Model (any vendor)
  participant H as Harness (any)
  participant R as brain_hook.py
  participant P as policy + hooks
  participant A as audit sink
  M->>H: run `git push --force origin main`
  H->>R: native PreToolUse / BeforeTool / preToolUse JSON
  R->>R: normalise -> {event: pre_tool, tool: {kind: shell, command}}
  R->>P: org rules (locked) + repo rules + scripts
  P-->>R: deny "force-push rewrites shared history"
  R->>A: {harness, event, tool_kind, decision, reason, ...}
  R-->>H: native deny (permissionDecision / decision / permission)
  H-->>M: tool error with the reason, so the model adapts
```

## Security model

* **Generated files are read-only to agents.** Policy denies edits and write-redirects to them, so an agent can't weaken its own rules by editing `.claude/settings.json`.
* **The runtime has a tamper digest.** Bundle and script are hashed into every native command.
* **Protected paths are enforced twice:** in the hook and, where the harness supports it, natively (for example Claude `permissions.deny`).
* **Audit records are privacy-preserving.** Prompts are recorded as a hash and length only. Commands are secret-redacted. Optionally, records are POSTed to `BRAIN_AUDIT_URL` (SIEM).
* **Hooks are a guardrail, not a sandbox.** Vendors say the same: some tool paths bypass hooks. Pair the brain with OS or container sandboxing and least-privilege credentials.

## Adding a new harness

1. Add its event and tool-name tables to `NATIVE_EVENTS` and `TOOL_KINDS` in `brain_hook.py`, plus a `render` branch for its output contract.
2. Add `targets/<harness>.py` to emit its files and report its lossy mappings.
3. Register it in `targets/__init__.py` and add payload fixtures to `tests/test_hook_runtime.py`.

The canonical brain, policy, memory and every repository's `.brain/` stay untouched. That is the point.
