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

[Architecture →](docs/02-architecture.md) · [Capability matrix →](docs/03-capability-matrix.md) · [Where to deploy →](docs/04-deployment-options.md) · [Deploy Brain Cloud →](docs/06-cloud-deployment.md) · [Roadmap →](docs/05-roadmap.md)

## Quickstart

```bash
pip install -e .                 # proprietary: install from this private repository, never public PyPI
cd your-repo

brain import claude              # migrate an existing Claude Code setup (backs up originals)
# or: brain init                 # start fresh

brain compile --force            # generate files for every harness (+ fidelity report)
brain check                      # CI: fail if generated files drift from .brain/
brain mcp                        # (harnesses start this themselves via their MCP config)
```

Now open the repository in Claude Code, Codex, Gemini CLI, Cursor or OpenCode. Every one of them gets the same instructions, skills, subagents, MCP servers, guardrails and memory.

## Brain Cloud: the hosted website, dashboard and MCP

`src/brain_cloud` is a production web app built on the same core. It's one Docker container plus PostgreSQL.

* **Public website:** landing page, docs, security page and a demo-request form.
* **Authentication:**
  * email and password with scrypt hashing and lockout
  * TOTP two-factor with recovery codes, enforceable per organisation
  * single sign-on through Google, Microsoft Entra ID, Okta or any OpenID Connect provider (PKCE)
  * roles (owner, admin, member, viewer), invitations and a security log
* **Dashboard:**
  * published brains with their portability report
  * memory search and review of what agents propose
  * a cross-harness audit log with per-harness analytics
  * scoped, expiring API tokens
* **Hosted MCP:** `/mcp/<org>/<brain>` gives every harness the same memory, skills and policy checks.
* **Hardening:** strict CSP (no inline JS or CSS), HSTS, CSRF, `__Host-` cookies.

| Website | Dashboard |
| --- | --- |
| ![Website](docs/images/website.png) | ![Dashboard](docs/images/dashboard.png) |

**Deploy it:** use one-click Render ([`render.yaml`](render.yaml)), your own server with automatic HTTPS ([`deploy/vps`](deploy/vps)), or Cloud Run, App Runner or Container Apps. Step-by-step guide: **[docs/06-cloud-deployment.md](docs/06-cloud-deployment.md)**.

```bash
brain publish --url https://brain.yourcompany.com --slug my-service   # CI: push the brain
brain memory pull                                                      # bring approved memory back into git
```

## Built for production

The product runs as one instance today and stays easy to grow:

* **Security:**
  * Argon2id passwords; TOTP 2FA with encrypted seeds; OIDC SSO with PKCE
  * database-backed rate limits and lockout
  * strict CSP, CSRF and HSTS; Host-header enforcement
  * zip-bomb-safe uploads; secret-redacted JSON logs with request IDs
  * the threat model and residual risks are written down
* **Reliability:**
  * Alembic migrations applied automatically under a lock
  * `/livez` and `/healthz` probes
  * built-in daily housekeeping and audit retention
  * nightly backups in the VPS stack
* **Supply chain:**
  * hash-locked dependencies and a digest-pinned base image
  * a read-only, non-root container with all capabilities dropped
  * CI gates: ruff (security rules), bandit, pip-audit, Trivy, and tests on SQLite and PostgreSQL
  * Dependabot updates
* **Capacity:** one 2-worker instance served about 520 page requests/s and about 5,700 audit events/s in load tests.
* **Licensing:** proprietary (see `LICENSE`, `SECURITY.md`). The package is marked `Private :: Do Not Upload`, so it can't be published to PyPI by accident.

Details: **[docs/07-engineering-and-security.md](docs/07-engineering-and-security.md)**.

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
| `brain export DIR` / `brain publish` / `brain memory pull` | flatten the brain / push it to Brain Cloud / pull approved memory |
| `brain audit` | cross-harness audit summary |
| `brain doctor` | installed harnesses, drift, and runtime checks |

## Repository map

```
src/brain/            loader, compiler, targets/ (one adapter per harness), runtime/brain_hook.py,
                      mcp_server.py, memory.py, exporter.py, importers/claude.py, cli.py
src/brain_cloud/      hosted website + dashboard + API + hosted MCP (FastAPI, SQLAlchemy, Jinja)
Dockerfile, render.yaml, deploy/vps/   production deployment (Render blueprint, Docker + Caddy + Postgres + backups)
requirements/cloud.lock                hash-pinned dependencies for the container
examples/acme-org/       organisation brain (locked policy, model roles, org skills and memory)
examples/acme-platform/  repository brain that extends it, plus all generated harness files
docs/                 research, architecture, capability matrix, deployment options, roadmap
deploy/               Dockerfile (hosted brain MCP) and docker-compose (brain MCP + LiteLLM + Ollama)
tests/                164 tests: harness payloads, policy parity, drift, import, MCP, cloud auth/2FA/SSO/CSRF/RBAC,
                      tenant isolation, upload safety, rate limits, log redaction, migrations (SQLite + PostgreSQL)
```

## Status and limits

* **Working and tested** (`pytest`: 164 passing; the cloud suite also runs against PostgreSQL in CI). The native file formats and hook contracts were checked against each vendor's documentation as of November 2026. The [capability matrix](docs/03-capability-matrix.md) lists which details are lower-confidence.
* **Not yet run end to end against the live CLIs.** That needs API keys and is the first roadmap item (gated conformance CI).
* **Hooks are a guardrail, not a sandbox.** Every vendor says the same. Pair the brain with OS or container sandboxing and least-privilege credentials.
