# Research: why switching agent harness or model breaks everything

*Status: November 2026. Formats checked against vendor documentation (sources at the end). Agent tooling changes monthly, so re-check before you rely on a detail.*

## 1. Executive summary

When a team "switches from Claude Code to Codex" (or Gemini CLI, Cursor, or an open-weight model in OpenCode), it is not switching a model. It is switching an **agent harness**: the runtime that owns instructions, skills, subagents, tools, hooks, permissions, memory and settings. Every harness stores these in its own files, with its own names, schemas, units and semantics.

The industry has standardised the **edges**:

* **MCP** for tools,
* **AGENTS.md** for instructions,
* **Agent Skills (`SKILL.md`)** for packaged know-how.

MCP and AGENTS.md were founding projects of the Linux Foundation's Agentic AI Foundation (AAIF) in December 2025, and Anthropic has since donated Agent Skills to it.

The **middle is still proprietary**:

* hooks (guardrails and automation)
* subagent definitions
* permission models
* memory stores
* model selection
* plugin and marketplace formats
* audit trails

That middle is where an enterprise's security policy, institutional knowledge and process encoding live. It is also what silently disappears in a migration.

Vendors confirm the problem by shipping one-way importers. OpenAI ships a `migrate-to-codex` skill and a `/import` command. Cursor reads `.claude/agents` and Claude-style hooks. These help you move *into* one vendor. They don't make you independent of any.

**Conclusion:** the portable unit must be an organisation-owned "brain", a single source of truth compiled into each harness's native format. Policy, memory and audit must be enforced by a vendor-neutral runtime that every harness calls. That is what this repository builds.

## 2. Anatomy of an agent harness

| Layer | What it holds | Claude Code | Codex | Gemini CLI | Cursor | OpenCode |
| --- | --- | --- | --- | --- | --- | --- |
| Model | which LLM, reasoning effort | `settings.json` `model`; agent `model: opus` | `config.toml` `model`, `model_reasoning_effort` | `settings.json` `model.name` | app setting | `opencode.json` `model: provider/id` |
| Instructions | conventions, rules | `CLAUDE.md` (+ `@imports`) | `AGENTS.md`, `AGENTS.override.md` | `GEMINI.md` or `context.fileName` | `AGENTS.md`, `.cursor/rules/*.mdc` | `AGENTS.md`, `instructions[]` |
| Skills | task playbooks | `.claude/skills/` | `.agents/skills/` | `.gemini/skills/` or `.agents/skills/` | `.cursor/skills/` or `.agents/skills/` | `.opencode/skills/`, `.claude/skills/`, `.agents/skills/` |
| Commands | user-triggered prompts | skills / `.claude/commands/*.md` | skills | `.gemini/commands/*.toml` | `.cursor/commands/*.md` | `.opencode/commands/*.md` |
| Subagents | specialised delegates | `.claude/agents/*.md` | `.codex/agents/*.toml` | `.gemini/agents/*.md` | `.cursor/agents/*.md` | `.opencode/agents/*.md` |
| Tools | MCP servers | `.mcp.json` | `config.toml [mcp_servers]` | `settings.json mcpServers` | `.cursor/mcp.json` | `opencode.json mcp` |
| Hooks | lifecycle automation and guardrails | `settings.json hooks` | `.codex/hooks.json` | `settings.json hooks` | `.cursor/hooks.json` | JS/TS plugins |
| Permissions | what the agent may do | allow/ask/deny rules, modes | sandbox + approval policy, `requirements.toml` | policy engine, trust | modes, hooks | per-agent `permissions` |
| Memory | durable knowledge | auto-memory files | memories feature | `save_memory` → `GEMINI.md` | memories | — |
| Distribution | org rollout | managed settings, plugins | `requirements.toml`, plugins | system settings, extensions | MDM / cloud hooks, plugins | config |

Each harness has around ten configuration surfaces, so a five-harness estate has about fifty places where "how our company's agent behaves" is written down.

## 3. What is standardised (and where it stops)

| Standard | Governance | Portable | Not covered |
| --- | --- | --- | --- |
| MCP | AAIF / Linux Foundation | the tool wire protocol; stdio and streamable HTTP transports; prompts; resources | where servers are configured, env-var syntax, allow-lists, per-tool filters, auth headers |
| AGENTS.md | AAIF | a Markdown file at the repo root | overlays, imports, size limits (Codex reads 32 KiB by default) |
| Agent Skills | agentskills.io (donated to AAIF) | `name`, `description`, body, support files | discovery path, `allowed-tools` enforcement, user-only vs model-invoked flags, model pinning |
| A2A | Linux Foundation | agent-to-agent calls | local subagent definitions |

## 4. The proprietary middle: concrete incompatibilities

### 4.1 Hooks

Hooks carry the enterprise's guardrails, and they are the least portable part of a setup.

| Concern | Claude Code | Codex | Gemini CLI | Cursor |
| --- | --- | --- | --- | --- |
| Pre-tool event | `PreToolUse` | `PreToolUse` | `BeforeTool` | `preToolUse` / `beforeShellExecution` |
| Prompt event | `UserPromptSubmit` | `UserPromptSubmit` | `BeforeAgent` | `beforeSubmitPrompt` |
| End-of-turn event | `Stop` | `Stop` | `AfterAgent` | `stop` |
| Deny a tool | `hookSpecificOutput.permissionDecision: "deny"` | same as Claude, or `decision: "block"` | `decision: "deny"` | `permission: "deny"` |
| "Keep working" on stop | `decision: "block"` + reason | `decision: "block"` + reason | `decision: "deny"` (forces a retry) | `followup_message` |
| Inject context | `additionalContext` | `additionalContext` | `hookSpecificOutput.additionalContext` | `additional_context` (snake_case) |
| Rewrite tool input | `updatedInput` | `updatedInput` | `hookSpecificOutput.tool_input` | `updated_input` |
| Shell tool name | `Bash` | `Bash` (plus `apply_patch` for edits) | `run_shell_command` | `Shell` |
| MCP tool name | `mcp__srv__tool` | `mcp__srv__tool` | `mcp_srv_tool` | `MCP:tool` |
| Timeout unit | seconds | seconds | **milliseconds** | seconds |
| `ask` support | yes | parsed but **unsupported**: the hook is marked failed and the tool runs | no | not enforced for `preToolUse` |
| Failure mode | non-blocking error | errors can let the tool run | non-JSON stdout means "allow" | crashes and timeouts allow by default; `failClosed` opt-in |

**What goes wrong in practice:** a team's `PreToolUse` hook that blocks `rm -rf` or force-pushes keeps working in Claude Code. After a switch it either never runs (different file, different event name) or runs and fails open (different output contract). Nothing warns you.

### 4.2 Subagents

* **Formats differ.** Codex uses TOML with `developer_instructions`. The others use Markdown with frontmatter, each with different keys (`tools` vs `tools[]` vs `readonly` vs `permissions[]`).
* **Semantics differ.**
  * Codex custom agents inherit the parent's sandbox and MCP servers, and can't narrow them. Tool limits become advisory.
  * Gemini subagents get isolated tool registries and can't call other subagents.
  * Cursor offers `readonly`.
  * OpenCode has allow/deny permission rules.
  * Claude Code has per-agent tool allow-lists, `skills` preload and `maxTurns`.
* **Model pinning.** Agent files hard-code vendor model IDs (`model: opus`, `model = "gpt-6.2-sol"`, `model: gemini-3-pro-preview`). A model change touches every agent file in every repo.

### 4.3 Skills and commands

The skills format converged, but delivery didn't:

* Discovery paths differ (`.claude/skills` vs `.agents/skills` vs `.cursor/skills`).
* `allowed-tools` is enforced by Claude Code and is only guidance elsewhere.
* The "user-only" flag is spelled `disable-model-invocation` in Claude and OpenCode, and `policy.allow_implicit_invocation` in Codex's `agents/openai.yaml`. Gemini has no equivalent.

Commands are converging into user-invocable skills. Until then, Gemini wants TOML with `{{args}}` while Claude and OpenCode use `$ARGUMENTS`.

### 4.4 MCP configuration

The protocol is shared but the configuration isn't. Four env-var syntaxes are in active use:

* `${VAR}` in Claude Code and Gemini CLI
* `${env:VAR}` in Cursor
* `{env:VAR}` in OpenCode
* no interpolation in Codex, which uses `env_vars` pass-through, `bearer_token_env_var` and `env_http_headers`

The HTTP key name is `url`, `httpUrl` or `type: "remote"` depending on the harness. Tool filtering is `includeTools`, `enabled_tools` or unsupported.

### 4.5 Memory, audit and identity

Each vendor keeps memory in its own store and format. Each produces its own logs, or none. Moving vendors loses accumulated decisions, and compliance teams lose a single audit trail. Independent analysts make the same point:

* TechTarget, 2026: lock-in has "moved beyond the model" into context, memory, integrations, business logic, and audit and governance records.
* Atlan: argues for a versioned, model-agnostic context layer delivered over MCP.

### 4.6 Open-weight models

Running Qwen, Llama or DeepSeek through vLLM or Ollama usually means a different harness, such as OpenCode, Goose, or Codex with a custom provider. Tool-calling reliability and context windows also differ. Three things matter more here than with frontier models:

* **Lean instructions.** Instructions must fit a smaller context.
* **On-demand loading.** Skills should load only when needed.
* **Guardrails outside the model.** Guardrails must not depend on the model following instructions.

A model gateway (LiteLLM or similar) exposes stable aliases, keeps provider keys off laptops and enforces data-residency routing.

## 5. Evidence from the vendors' own migration tooling

OpenAI's curated `migrate-to-codex` skill (docs checked April 2026) is the most detailed public list of what doesn't survive a migration. Highlights:

* `allowed-tools` is "preserved as prompt guidance, not a Codex permission boundary".
* Claude hook types `prompt`, `agent` and `http`, and `async` hooks: "Codex parses `prompt` / `agent` but skips them".
* Subagent `permissionMode`, `hooks`, `memory`, `background`, `isolation` and `maxTurns` have no equivalent.
* "Hooks in skills, agents, and plugins": no direct equivalent.
* Plugin marketplaces: manual migration only.

Codex's hook engine has since grown (`PermissionRequest`, `SubagentStart`/`SubagentStop`, MCP-tool hooks, async), which proves the point: **the mapping is a moving target.** Hand-written migrations rot. A compiler with a maintained adapter per harness doesn't.

## 6. Failure modes ranked by enterprise impact

1. **Silent guardrail loss.** Security hooks don't port, or port and fail open.
2. **Knowledge loss.** Decisions and lessons live in a vendor's memory, or in someone's head.
3. **Config drift.** The same rule copied into five formats diverges within weeks.
4. **Model pinning.** Swapping a model is a multi-repo refactor.
5. **Audit fragmentation.** No single answer to "what did agents do on our code this week?"
6. **Secret sprawl.** Provider keys and four env-var syntaxes on every laptop.
7. **Behaviour drift.** Identical context can behave differently under another model. You need parity evals, not hope.

## 7. Design principles that follow

1. **One source of truth, owned by the organisation, in git.** Compile to native formats and never hand-edit generated files (CI enforces this).
2. **Lean on the standards.** Use AGENTS.md, SKILL.md and MCP wherever they suffice. Only translate the proprietary middle.
3. **Make enforcement independent of the harness.** One hook runtime that every harness calls, with one policy and one audit format. It fails closed and detects tampering.
4. **Serve live capabilities over MCP.** Memory, skill catalogue and policy checks reach any MCP-capable agent, including bare open-weight runners.
5. **Use roles, not model IDs.** Agents ask for `smart`, `fast`, `deep` or `local`. One file maps roles to vendors, and a gateway can serve them.
6. **Be explicit about lossiness.** Every compile prints what mapped 1:1, what degraded and what was dropped, per harness.
7. **Let organisations inherit.** Org guardrails are locked; repositories can add to them but never remove them.

## Sources

* Linux Foundation: [Formation of the Agentic AI Foundation](https://www.linuxfoundation.org/press/linux-foundation-announces-the-formation-of-the-agentic-ai-foundation) (MCP, goose, AGENTS.md); OpenAI: [Agentic AI Foundation](https://openai.com/index/agentic-ai-foundation/)
* Anthropic: [Donating Agent Skills to the Agentic AI Foundation](https://www.anthropic.com/news/donating-agent-skills-to-the-agentic-ai-foundation); [agentskills.io](https://agentskills.io)
* OpenAI: [`migrate-to-codex` skill](https://github.com/openai/skills/blob/main/skills/.curated/migrate-to-codex/SKILL.md) and its `references/differences.md`; [Codex hooks](https://developers.openai.com/codex/hooks); [Codex subagents](https://developers.openai.com/codex/subagents)
* Google: [Gemini CLI hooks](https://geminicli.com/docs/hooks/) and [hooks reference](https://github.com/google-gemini/gemini-cli/blob/main/docs/hooks/reference.md); [subagents](https://github.com/google-gemini/gemini-cli/blob/main/docs/core/subagents.md); [skills](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/skills.md); [Subagents have arrived in Gemini CLI](https://developers.googleblog.com/subagents-have-arrived-in-gemini-cli/)
* Cursor: [Hooks](https://cursor.com/docs/hooks); [Subagents](https://cursor.com/docs/subagents); [Skills](https://cursor.com/docs/skills); forum report on [hooks failing open on malformed JSON](https://forum.cursor.com/t/beforeshellexecution-hook-malformed-json-response-silently-allows-command-instead-of-blocking/152669)
* OpenCode: [Agents](https://opencode.ai/docs/agents/); [Skills](https://opencode.ai/docs/skills/)
* Comparisons and analysis: [Hook systems in Gemini CLI, Claude Code and Codex](https://lilting.ch/en/articles/gemini-cli-hooks-research); [Codex agent migration system](https://codex.danielvaughan.com/2026/05/13/codex-cli-agent-migration-system-import-claude-code-sessions-skills-config/); TechTarget, [AI vendor lock-in moves beyond the model](https://www.techtarget.com/news/AI-vendor-lock-in-moves-beyond-the-model); Atlan, [Context portability for AI agents](https://atlan.com/know/ai-agent/context-portability/); Snowflake, [Enterprise guide to MCP gateways](https://www.snowflake.com/en/blog/engineering/enterprise-mcp-gateway-ai-agent-governance/)
