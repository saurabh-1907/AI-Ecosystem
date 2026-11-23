# Enterprise Brain

**Write your company's AI agent setup once. Run it on Claude Code, Codex, Gemini CLI, Cursor, OpenCode, or any open-weight model, and switch any time without rewriting anything.**

## The problem

Moving a team from Claude Code to Codex, Gemini CLI or an open-source model breaks far more than the model. You lose:

* **Guardrails.** Hooks that block `rm -rf` or force-pushes live in a vendor-specific file with a vendor-specific contract (`permissionDecision` vs `decision: deny` vs `permission: deny`). After a switch they silently stop running, or run and fail open.
* **Knowledge.** Decisions and lessons sit in one vendor's memory store.
* **Process.** Skills, subagents, commands and MCP config each use different paths, schemas, tool names, timeout units (seconds vs milliseconds) and four different `${VAR}` syntaxes.
* **Model choice.** `model: opus` is hard-coded in every agent file in every repository.

MCP, AGENTS.md and Agent Skills standardised the edges. Hooks, subagents, permissions, memory, model selection and audit, which is where enterprise policy lives, remain proprietary. [Read the research →](docs/01-research-lock-in.md)

## The idea: one brain, many bodies

```
                 .brain/  (git, PR-reviewed, org-owned)
   instructions · skills · subagents · MCP · hooks · policy · memory · model roles
                              │  brain compile
     ┌──────────────┬─────────┼──────────┬───────────┬──────────────┐
  Claude Code     Codex    Gemini CLI   Cursor     OpenCode     LiteLLM gateway
  CLAUDE.md       AGENTS.md .gemini/    .cursor/   opencode.json  smart/fast/deep/local
  .claude/ .mcp   .codex/   .agents/skills (shared) .opencode/    → Claude/GPT/Gemini/vLLM
     └──────── every hook event ──► .brain/runtime/brain_hook.py ◄── one policy, one audit trail
     └──────── MCP ──► brain mcp: memory_search/write · skills · policy_check · prompts
```

* **Compiler.** It emits each harness's native files, de-duplicates the shared ones (`AGENTS.md` and `.agents/skills/` serve four harnesses) and prints a fidelity report: what mapped 1:1, what degraded, what has no equivalent. Nothing is lost silently.
* **Universal hook runtime.** A single stdlib-only Python file that every harness calls:
  * It normalises each harness's payload, runs one policy plus your hooks, and answers in that harness's exact output contract.
  * It fails closed, detects tampering, and audits every decision in one format.
  * Existing Claude Code hook scripts keep working unchanged under Gemini, Cursor, Codex and OpenCode (`compat: claude`).
* **Brain MCP server.** Organisational memory (Markdown in git, SQLite FTS index), the skills catalogue, policy checks, and skills exposed as MCP prompts. Any MCP client can use it, including bare open-weight runners.
* **Model roles.** Agents ask for `smart`, `fast`, `deep` or `local`. One file maps roles to vendors, so swapping a model is a one-line diff, and the gateway target serves the same roles to any OpenAI-compatible client.
* **Org inheritance.** `extends: [../acme-org]`. Org guardrails are locked: repositories can add rules but never remove them.

[Architecture →](docs/02-architecture.md) · [Capability matrix →](docs/03-capability-matrix.md) · [Where to deploy →](docs/04-deployment-options.md) · [Roadmap →](docs/05-roadmap.md)

## Quickstart

```bash
pip install -e .                 # or: pipx install enterprise-brain
cd your-repo

brain import claude              # migrate an existing Claude Code setup (backs up originals)
# or: brain init                 # start fresh

brain compile --force            # generate files for every harness (+ fidelity report)
brain check                      # CI: fail if generated files drift from .brain/
brain mcp                        # (harnesses start this themselves via their MCP config)
```

Now open the repository in Claude Code, Codex, Gemini CLI, Cursor or OpenCode. Every one of them gets the same instructions, skills, subagents, MCP servers, guardrails and memory.

## The same guardrail in every harness

From the example brain in [`examples/acme-platform`](examples/acme-platform). The policy comes from the org brain it extends, plus repository rules:

| Agent tries | Claude Code | Codex | Gemini CLI | Cursor | OpenCode |
| --- | --- | --- | --- | --- | --- |
| `git push --force origin main` | deny | deny | deny | deny | deny |
| `cat .env` | deny | deny | deny | deny | deny |
| edit `AGENTS.md` (generated) | deny | deny | deny | deny | deny |
| `terraform apply` | ask | deny (approval required) | deny (approval required) | deny (approval required) | deny |
| prompt containing an AWS key | blocked | blocked | blocked | blocked | — |
| `pytest -q` | allow | allow | allow | allow | allow |

Each cell is rendered in that harness's native format and verified in [`tests/test_hook_runtime.py`](tests/test_hook_runtime.py). `ask` becomes a fail-safe deny wherever the harness can't enforce "ask".

## What a `.brain/` looks like

```
.brain/
  brain.yaml              name, targets, model roles (smart → sonnet / gpt-6.2-sol / gemini-3-pro …), extends
  instructions/*.md       shared → AGENTS.md; `targets: [claude]` frontmatter → harness overlay
  skills/<name>/SKILL.md  Agent Skills standard (+ invocation, argument-hint, canonical allowed-tools)
  agents/<name>.md        subagents: model is a ROLE, tools are capabilities (read/search/edit/shell/web/mcp)
  mcp.yaml                MCP servers, canonical ${VAR} syntax
  hooks.yaml              builtin:policy | builtin:context | builtin:audit | your script | compat: claude
  policy.yaml             shell deny/ask, protected/readonly paths, secret patterns, MCP allow-list
  memory/<kind>/*.md      decisions, facts, runbooks, lessons, glossary (pin: true → injected everywhere)
```

Generated and committed: `AGENTS.md`, `CLAUDE.md`, `.claude/`, `.mcp.json`, `.codex/`, `.agents/skills/`, `.gemini/`, `.cursor/`, `opencode.json`, `.opencode/`, `.brain/runtime/` and `.brain/brain.lock.json`.

## Commands

| Command | Does |
| --- | --- |
| `brain init [--example]` | scaffold a `.brain/` |
| `brain import claude` | convert `CLAUDE.md`, `.claude/{skills,commands,agents}`, `.mcp.json`, hooks and permissions |
| `brain compile [--target X] [--force] [--dry-run]` | generate native files plus the fidelity report |
| `brain check` | drift detection for CI |
| `brain report` / `brain matrix` | per-item fidelity / cross-harness capability matrix |
| `brain mcp [--http HOST:PORT] [--readonly]` | serve the brain over MCP |
| `brain memory search ...` / `brain memory add --title ...` | organisational memory from the terminal |
| `brain audit` | cross-harness audit summary |
| `brain doctor` | installed harnesses, drift, and runtime checks |

## Repository map

```
src/brain/            loader, compiler, targets/ (one adapter per harness), runtime/brain_hook.py,
                      mcp_server.py, memory.py, importers/claude.py, cli.py
examples/acme-org/       organisation brain (locked policy, model roles, org skills and memory)
examples/acme-platform/  repository brain that extends it, plus all generated harness files
docs/                 research, architecture, capability matrix, deployment options, roadmap
deploy/               Dockerfile (hosted brain MCP) and docker-compose (brain MCP + LiteLLM + Ollama)
tests/                126 tests: every harness payload shape, policy parity, drift, import, MCP
```

## Status and limits

* **v0.1, working and tested** (`pytest`: 126 passing). The native file formats and hook contracts were checked against each vendor's documentation as of November 2026. The [capability matrix](docs/03-capability-matrix.md) lists which details are lower-confidence.
* **Not yet run end to end against the live CLIs.** That needs API keys and is the first roadmap item (gated conformance CI).
* **Hooks are a guardrail, not a sandbox.** Every vendor says the same. Pair the brain with OS or container sandboxing and least-privilege credentials.
