# Roadmap

## Done in v0.1

* [x] Canonical `.brain/` format: instructions, skills, subagents, MCP, hooks, policy, memory, model profiles
* [x] Compilers for Claude Code, Codex, Gemini CLI, Cursor, OpenCode and the LiteLLM gateway, with a per-item fidelity report
* [x] Org inheritance (`extends`) with locked guardrails
* [x] Universal hook runtime: stdlib only, normalise → policy → render, fail-closed, tamper digest, Claude-compat mode, JSONL/HTTP audit
* [x] Brain MCP server: stdio + streamable HTTP; memory, skills, policy check, instructions, prompts
* [x] `brain import claude`, `brain check` (CI drift), `brain matrix`, `brain report`, `brain audit`, `brain doctor`
* [x] 126 tests covering every harness payload shape, policy parity, drift, import and MCP

## Done in v0.2 (Brain Cloud)

* [x] Hosted website, dashboard and API in one container (FastAPI + PostgreSQL)
* [x] Authentication: scrypt passwords and lockout; TOTP 2FA with recovery codes; OIDC SSO with PKCE; invitations; roles; security log
* [x] Hosted MCP per brain, with agent memory proposals reviewed by admins and `brain memory pull`
* [x] Cross-harness audit ingest and analytics; `brain publish` from CI
* [x] Render blueprint, VPS stack with Caddy automatic HTTPS, Postgres-backed CI
* [x] Hardening: Argon2id, encrypted TOTP seeds, DB-backed rate limits, zip-bomb-safe uploads, log redaction, Alembic migrations, daily housekeeping, hash-locked supply chain, CI security gates

## Next

* [ ] **Independent penetration test** before the first enterprise customer; fix findings
* [ ] **Separate CLI distribution** (customer-facing wheel without the cloud code), served to authenticated customers
* [ ] **SAML** through an IdP broker, SCIM user provisioning, audit retention settings in the UI
* [ ] **Billing and plans** if Brain Cloud is offered as a public SaaS
* [ ] **Live conformance CI:** a gated job that installs each CLI, runs a scripted session in headless mode (`claude -p`, `codex exec`, `gemini -p`, `cursor-agent -p`, `opencode run`) and asserts the guardrails fire. Needs API keys as CI secrets.
* [ ] **Parity evals:** golden tasks per harness and profile, with pass rate tracked over time so profile swaps are data-driven.
* [ ] **Importers** for Codex (`.codex/`), Gemini CLI (`.gemini/`), Cursor (`.cursor/`) and OpenCode, so migration works in any direction.
* [ ] **`brain compile --scope user|system`:** emit managed / system settings (Claude managed settings, Codex `requirements.toml`, Gemini system settings, Cursor MDM) for Phase 1 distribution.
* [ ] **Remote `extends`:** a git URL pinned to a commit, with signature verification and a local cache.
* [ ] **Plugin packaging:** export the brain as a Claude Code plugin, a Codex plugin and a Gemini CLI extension for marketplace-style distribution.
* [ ] **Semantic memory** (optional embeddings, pgvector backend for hosted mode), supersession and retention policies.
* [ ] **Windows:** `commandWindows` variants for hook commands.
* [ ] **Additional harnesses:** GitHub Copilot coding agent, Goose, Amp, Windsurf, Kiro, Aider (each is one adapter plus a runtime table).
* [ ] **A2A bridge:** expose brain subagents as A2A remote agents for cross-harness delegation.
