# Engineering and security

This guide is for anyone who runs or extends Brain Cloud. It covers four things: the technology choices and their reasons, the security controls and their known limits, how to operate a single production instance, and how to add features without rework.

## 1. Is Python right for an enterprise product?

Yes, for this workload. The reasons are concrete:

| Concern | Reality for Brain Cloud |
| --- | --- |
| **Where time goes** | Almost every request is I/O: PostgreSQL queries, HTTPS, small JSON payloads. Python's speed doesn't limit I/O-bound web services. Database round-trips do, and they cost the same from any language. |
| **Measured capacity** | One instance with 2 workers, on a shared 4-vCPU test box, served about 520 page or health requests/s, about 160 MCP memory searches/s, and about 115 audit uploads/s (50 events each, so roughly 5,700 events/s). Every request succeeded. That is orders of magnitude above what a small or mid-size user base generates. |
| **CPU-heavy parts** | Password hashing (Argon2id, written in C) and brain compilation on publish. Both are short, run in worker threads, and are rate-limited. |
| **Maturity** | FastAPI, SQLAlchemy, Alembic, Uvicorn and psycopg are widely used in production and actively maintained. The security libraries (`argon2-cffi`, `cryptography`) are the standard choices. |
| **Hiring and AI tooling** | Python is the language of the AI ecosystem this product integrates with. Every harness SDK and most MCP tooling support it first. |
| **Type safety and maintainability** | The code uses type hints and dataclasses. CI runs lint (with security rules), SAST and tests on two databases. |

**When we would add another language:** only if profiling ever shows a CPU-bound hot path that matters to users. That path would become a small separate service behind the same API. The architecture (a stateless app plus PostgreSQL, with a versioned API) allows this without touching the rest.

## 2. Architecture

```
src/brain/          core library + `brain` CLI (compiler, hook runtime, MCP server, memory, importers)
src/brain_cloud/    hosted product (FastAPI)
  config.py         all settings from environment variables (12-factor)
  models.py         SQLAlchemy models (single source of truth for the schema)
  migrations/       Alembic migrations (every schema change ships as a migration)
  security.py       Argon2id, tokens, TOTP, field encryption, signed values
  web.py            request plumbing: sessions, RBAC, CSRF, rate limits, rendering
  logs.py           JSON logs, request IDs, secret-path redaction
  storage.py        safe upload validation and snapshot cache
  maintenance.py    daily housekeeping and retention
  routes/           one module per area: public, auth, account, dashboard, api, mcp
  templates/ static/  server-rendered UI (no inline scripts or styles: strict CSP)
```

**Request path:**

```
proxy (TLS) → middleware (request ID, host check, size limit, security headers, access log)
           → route → dependencies (session / API token, role check, CSRF, rate limit) → models → PostgreSQL
```

**Design rules:**

* **The app is stateless.** All state lives in PostgreSQL. `DATA_DIR` is only a disposable cache.
* **Blocking work never runs on the event loop.** Handlers are plain `def` functions, so FastAPI runs them in its thread pool. Handlers that must `await` a request body read it first, then hand the database work to `run_in_threadpool` with their own session. A load test caught a deadlock when this rule was broken; the regression is covered.
* **Every query is organisation-scoped.** Tenant isolation is enforced in the queries themselves, not only in the UI.
* **Secrets never reach logs, URLs (except single-use links, which are redacted from logs) or the repository.**

## 3. Security controls

| Area | Control |
| --- | --- |
| Passwords | Argon2id (64 MiB, t=3); legacy hashes upgraded at login; 12-character minimum; common passwords rejected; constant-time responses for unknown accounts |
| Brute force | Per-account lockout (8 failures → 15 minutes); per-network login cap; database-backed rate limits that hold across worker processes, on sign-up, password reset, contact form, publish, audit ingest and MCP (per token) |
| Two-factor | TOTP with replay protection and 10 hashed single-use recovery codes; can be required per organisation; TOTP seeds **encrypted at rest** (Fernet; key from `ENCRYPTION_KEY` or derived from `SECRET_KEY` via HKDF) |
| SSO | OIDC authorization code with PKCE, state and nonce; issuer and audience checks; allowed domains; local 2FA still required unless `OIDC_TRUST_IDP_MFA=true` |
| Sessions | Server-side, stored as hashes, in `__Host-` cookies (Secure, HttpOnly, SameSite=Lax); rotated after 2FA; idle and absolute expiry; password change or reset signs out other sessions |
| Web | CSRF tokens plus Origin checks; strict CSP; HSTS; X-Frame-Options DENY; CORP/COOP; `no-store` on private pages and APIs; Host-header enforcement in production; proxy headers trusted only from `FORWARDED_ALLOW_IPS` |
| API tokens | 256-bit random, SHA-256 at rest, scoped, expiring, revocable, shown once |
| Authorisation | Roles (owner, admin, member, viewer); the last owner can't be removed; nobody can act above their own role; platform admins need a verified email |
| Uploads | Bounded gzip decompression (zip-bomb safe); only regular files under `.brain/`; no links, absolute paths or `..`; brains are validated and compiled before acceptance |
| Logging | JSON logs with request IDs; secret paths (`/invite/…`, `/reset-password/…`, `/verify-email/…`) redacted; email bodies never logged in production; 500 errors show a reference ID, never a stack trace |
| Container | Base image pinned by digest; dependencies hash-verified; non-root user; runs with a read-only root filesystem, all capabilities dropped and `no-new-privileges` |
| Supply chain | Hash lock (`requirements/cloud.lock`); CI runs ruff (security rules), bandit, pip-audit, a lock-freshness check and a Trivy image scan; Dependabot updates |

### Threat model highlights and residual risks

* **Database compromise.** Passwords (Argon2id), tokens (SHA-256) and TOTP seeds (encrypted) are useless to an attacker. Brain content and audit events are readable, so use encrypted managed PostgreSQL storage. Render, RDS and Cloud SQL encrypt at rest by default.
* **Stolen API token.** Limit the blast radius with scopes and expiry, and revoke tokens in the dashboard. A token can't reach another organisation.
* **Malicious brain upload.** Contained by the upload checks above. The hosted MCP runs read-only on the snapshot and never executes hook scripts server-side.
* **Hook runtime on developer machines.** It executes commands from the repository's reviewed `.brain/hooks.yaml`, by design, exactly like every harness's native hooks. It enforces a digest so tampering fails closed. Hooks are a guardrail, not a sandbox.
* **What no codebase can promise.** "Zero vulnerabilities" is not a guarantee anyone can honestly make. What this project does: layered controls, automated scanning on every change, dependency monitoring, and a disclosure policy (`SECURITY.md`). **Before selling to enterprises, commission an independent penetration test** and fix its findings.

## 4. Operating one production instance

| Task | How |
| --- | --- |
| Deploy | Render blueprint (`render.yaml`) or `deploy/vps` (Docker + Caddy + PostgreSQL + nightly backups) |
| Migrations | Automatic: `brain-cloud serve` runs `migrate` under a PostgreSQL advisory lock before serving. Manual: `brain-cloud migrate` |
| Health | `/livez` (process up), `/healthz` (database reachable). Point uptime monitoring at `/healthz` |
| Logs | JSON on stdout. Filter by `request_id` (also returned as the `X-Request-ID` header and shown on error pages) |
| Housekeeping | Runs daily inside the app: expired sessions, tokens, invites and rate-limit rows, plus audit retention (`AUDIT_RETENTION_DAYS`, default 365). Manual: `brain-cloud maintenance` |
| Backups | Render paid PostgreSQL: automatic. VPS: the `backup` service writes 7 daily and 12 monthly dumps to `./backups`; copy them off-site |
| Restore | `pg_restore --clean --if-exists -d "$DATABASE_URL" brain-Mon.dump`, then restart the app (migrations reconcile) |
| Config check | `brain-cloud check-config` (database reachable, schema at head, SMTP and SSO status) |
| Rotate `SECRET_KEY` | Signs everyone out. If `ENCRYPTION_KEY` isn't set, users must also re-enrol 2FA. Set a dedicated `ENCRYPTION_KEY` (`python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"`) to decouple them |

**Growing without re-architecting.** Scale vertically first: a bigger instance, then `WEB_CONCURRENCY=4`, then `DB_POOL_SIZE`. Because the app is stateless and rate limits, lockouts and sessions live in PostgreSQL, running a second instance later is a configuration change, not a rewrite.

## 5. Adding features safely

1. **Change a model:**
   1. Edit `models.py`.
   2. Generate the migration with `alembic revision --autogenerate -m "..."` (see `migrate.alembic_config`), review it, and commit it.
   3. The CI test `test_migrations_match_models` fails if you forget.
2. **New page or API.** Add a route module under `routes/`, or extend an existing one. Use `require_member("<role>")` for access, `csrf_protect` on form posts, and `enforce_rate` on anything costly. Scope every query by `ctx.org.id` or `tok.org_id`.
3. **Breaking API change.** Add `/api/v2` alongside `/api/v1`. The CLI and hook runtime keep working against v1.
4. **New harness.** Add an adapter in `src/brain/targets/` plus its event and tool tables in the hook runtime (see the architecture doc). The cloud needs no change.
5. **Every change ships with tests.** CI runs them on SQLite and PostgreSQL, plus all the security scans.
