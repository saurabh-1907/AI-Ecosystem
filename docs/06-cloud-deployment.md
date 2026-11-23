# Deploy Brain Cloud (website, dashboard, hosted MCP)

Brain Cloud is the hosted face of Enterprise Brain. It is one stateless container plus PostgreSQL, and it provides:

* **A public website:** landing page, docs, security page and a "book a demo" form.
* **Authentication:**
  * email and password, hardened as described in [Security features](#security-features-what-you-get)
  * two-factor codes (TOTP)
  * single sign-on through Google, Microsoft Entra ID, Okta or any OpenID Connect provider
  * roles, invitations and a security log
* **A dashboard:**
  * the brains you publish, each with its portability report
  * organisational memory, with review of what agents propose
  * a cross-harness audit log
  * API tokens
* **A hosted MCP endpoint per brain** (`/mcp/<org>/<brain>`), which every agent harness connects to with a bearer token.

```
Browser ──HTTPS──► Brain Cloud container ──► PostgreSQL
Agents (Claude Code, Codex, Gemini CLI, Cursor, OpenCode) ──MCP + bearer token──► /mcp/<org>/<brain>
Hook runtime in every repo ──BRAIN_AUDIT_URL──► /api/v1/audit
CI ──brain publish──► /api/v1/brains/<brain>/versions
```

Pick **one** of the three options below. Option A is the fastest. Option B gives you full control on any server.

---

## Option A: Render (recommended, no servers to manage)

**You need:**

* this repository on GitHub
* a [Render](https://render.com) account
* optionally, a domain and an email-sending provider (see [Email](#email-password-resets-and-invitations))

1. **Create the stack.** In Render, choose **New → Blueprint**, connect the GitHub repository and pick the branch. Render reads [`render.yaml`](../render.yaml) and creates:
   * the `enterprise-brain` web service, built from the [`Dockerfile`](../Dockerfile)
   * a managed PostgreSQL database, `enterprise-brain-db`
   * a random `SECRET_KEY`
2. **Fill in the prompted values.** You can leave them blank and add them later. Set `PLATFORM_ADMIN_EMAILS` to your own email.
3. Click **Apply** and wait for the first build, which takes about 3-5 minutes. The service URL looks like `https://enterprise-brain-xxxx.onrender.com`. HTTPS is automatic.
4. **Create the first account.** Open `https://<your-url>/signup`.
   * With `SIGNUP_MODE=bootstrap` (the default), only this first account can sign up. It becomes the **owner** of your organisation.
   * Everyone after that joins by invitation.
5. **Secure the owner account immediately:**
   * Go to **Account & security → Set up two-factor authentication**.
   * Save the recovery codes it shows you.
6. **Use your own domain** (for example `brain.yourcompany.com`):
   1. In Render, go to **Settings → Custom Domains → Add**.
   2. Create the CNAME record Render shows you at your DNS provider. Render issues the TLS certificate.
   3. Set the environment variable `BASE_URL=https://brain.yourcompany.com` and redeploy. Cookies, emails, SSO redirects and MCP URLs all use `BASE_URL`.

Use a **paid** Render PostgreSQL plan for production (free databases expire) and turn on backups. Check Render's pricing page for current plans.

## Option B: your own server (Docker + automatic HTTPS)

This works on any Linux server: AWS EC2 or Lightsail, DigitalOcean, Hetzner, Azure, GCP, or on-prem. A server with 2 vCPU and 2-4 GB RAM is enough to start.

1. **Point your domain at the server.** Create a DNS **A record** `brain.yourcompany.com → <server IP>`, and open ports **80** and **443**.
2. **Install Docker:**

   ```bash
   curl -fsSL https://get.docker.com | sh
   ```

3. **Get the code and configure it:**

   ```bash
   git clone https://github.com/saurabh-1907/AI-Ecosystem.git && cd AI-Ecosystem/deploy/vps
   cp .env.example .env
   python3 -c "import secrets;print('SECRET_KEY='+secrets.token_urlsafe(48));print('POSTGRES_PASSWORD='+secrets.token_urlsafe(24))"
   nano .env   # paste both values, set DOMAIN, email and (optionally) SSO settings
   ```

4. **Start it:**

   ```bash
   docker compose up -d --build
   ```

   [Caddy](https://caddyserver.com) obtains and renews a Let's Encrypt certificate automatically. Open `https://brain.yourcompany.com/signup` and continue from step 4 of Option A.
5. **Back up nightly** (add to cron):

   ```bash
   docker compose exec -T db pg_dump -U brain brain | gzip > /backups/brain-$(date +%F).sql.gz
   ```

6. **Update to a new version:**

   ```bash
   git pull && docker compose up -d --build
   ```

## Option C: managed containers on your cloud

Deploy the same image anywhere that runs a container plus PostgreSQL:

| Cloud | Container service | Database |
| --- | --- | --- |
| Google Cloud | Cloud Run (min instances 1) | Cloud SQL for PostgreSQL |
| AWS | App Runner or ECS Fargate | RDS PostgreSQL |
| Azure | Container Apps | Azure Database for PostgreSQL |

Set the [environment variables](#environment-variables) below. Point the health check at `/healthz` and route HTTPS to container port `8000`.

---

## Configure authentication

### First administrator

* **`SIGNUP_MODE=bootstrap`** (default): the first person to sign up becomes the owner. After that, sign-up closes and people join by invitation (**Settings → Members → Invite**).
* **`SIGNUP_MODE=invite`**: nobody can sign up. Create the first owner from the server shell, then open the printed link:

  ```bash
  brain-cloud invite --org "Your Company" --email you@yourcompany.com --role owner
  ```

  On Render, run this in the service **Shell** tab. On a VPS, run `docker compose exec app brain-cloud invite ...`.
* **`SIGNUP_MODE=open`**: anyone can create an organisation. Use this only if you run Brain Cloud as a public SaaS.

### Email: password resets and invitations

Without email, invitation links are shown on screen for you to copy, but password resets can't be delivered. Configure any SMTP provider and verify your sending domain (SPF/DKIM) with them:

| Provider | `SMTP_HOST` | `SMTP_USER` | `SMTP_PASSWORD` |
| --- | --- | --- | --- |
| Resend | `smtp.resend.com` | `resend` | API key |
| Postmark | `smtp.postmarkapp.com` | server token | server token |
| SendGrid | `smtp.sendgrid.net` | `apikey` | API key |
| Amazon SES | `email-smtp.<region>.amazonaws.com` | SMTP user | SMTP password |

Also set `SMTP_PORT=587` and `MAIL_FROM="Enterprise Brain <no-reply@yourcompany.com>"`.

### Single sign-on (OpenID Connect)

**Every provider:** register a *web* application with the redirect URI `https://<BASE_URL host>/auth/oidc/callback`, then set the variables in the table:

| Provider | `OIDC_ISSUER` | Where to create the app |
| --- | --- | --- |
| Google Workspace | `https://accounts.google.com` | Google Cloud Console → APIs & Services → Credentials → OAuth client ID (Web application) |
| Microsoft Entra ID | `https://login.microsoftonline.com/<tenant-id>/v2.0` | Entra admin center → App registrations → New registration (Web) → Certificates & secrets |
| Okta | `https://<your-org>.okta.com` (or `/oauth2/default`) | Okta admin → Applications → Create App Integration → OIDC, Web |
| Auth0 / Keycloak | your tenant / realm URL | the provider's OIDC client settings |

Then set:

* `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET`
* `OIDC_NAME` (button label, e.g. `Google`)
* `OIDC_ALLOWED_DOMAINS` (e.g. `yourcompany.com`)
* `OIDC_DEFAULT_ORG`: your organisation's slug, shown in **Settings → Organisation**. New SSO users join it with `OIDC_DEFAULT_ROLE`, which defaults to `member`.

The login page then shows **Continue with Google** (or whatever name you set). By default, users who turned on local two-factor are still asked for their code after SSO. If your identity provider enforces MFA for everyone (typical for Okta and Entra ID conditional access), set `OIDC_TRUST_IDP_MFA=true` so SSO sign-ins satisfy two-factor requirements on their own.

### Enforce two-factor for everyone

1. Enable 2FA on the owner account (the app requires this first, so you can't lock yourself out).
2. Go to **Settings → Organisation** and turn on **Require two-factor authentication**. Members without 2FA are sent to set it up before they can use the dashboard.

---

## Connect your agents and CI

1. **Create tokens.** In **Settings → API tokens**, create:
   * `ci-publish` with the `publish` and `memory` scopes, for CI
   * one token per developer or machine with the `mcp` and `audit` scopes
2. **Publish the brain on every merge** with a GitHub Actions workflow in each repository that has a `.brain/`:

   ```yaml
   name: publish-brain
   on: { push: { branches: [main] } }
   jobs:
     publish:
       runs-on: ubuntu-latest
       steps:
         - uses: actions/checkout@v4
         # Proprietary package: install from your private repository (or private package index), never public PyPI.
         - run: pip install "enterprise-brain @ git+https://x-access-token:${{ secrets.BRAIN_REPO_TOKEN }}@github.com/<your-org>/AI-Ecosystem.git" && brain check && brain publish --slug my-service
           env:
             BRAIN_CLOUD_URL: https://brain.yourcompany.com
             BRAIN_CLOUD_TOKEN: ${{ secrets.BRAIN_CLOUD_TOKEN }}
   ```

3. **Connect each harness to the hosted MCP.** The brain's page in the dashboard shows copy-paste snippets for Claude Code, Codex and Gemini CLI. Cursor and OpenCode take the same URL and header.
4. **Send the audit trail.** Set this on developer machines or in your MDM profile:

   ```bash
   export BRAIN_AUDIT_URL=https://brain.yourcompany.com/api/v1/audit
   export BRAIN_AUDIT_TOKEN=ebk_...
   ```

5. **Bring approved memory back into git.** Agents propose memory through MCP, and admins approve it in **Memory**. Then commit it:

   ```bash
   brain memory pull
   ```

## Go-live checklist

- [ ] `BASE_URL` is your `https://` domain, and `ENVIRONMENT=production` (the default in the image)
- [ ] `SECRET_KEY` is set (Render generates it; on a VPS use `secrets.token_urlsafe(48)`) and never committed
- [ ] Email works: request a password reset for your own account and receive it
- [ ] The owner has 2FA on and has saved the recovery codes; **Require two-factor** is on for the organisation
- [ ] SSO is configured (optional) with `OIDC_ALLOWED_DOMAINS` restricted to your domain
- [ ] PostgreSQL backups are enabled and a restore has been tested once
- [ ] An uptime monitor watches `https://<domain>/healthz`
- [ ] `brain-cloud check-config` reports the schema at head; logs show JSON lines with request IDs
- [ ] Optional: a dedicated `ENCRYPTION_KEY` is set and stored in your password manager (protects 2FA seeds independently of `SECRET_KEY`)
- [ ] An independent penetration test is booked before the first enterprise customer goes live
- [ ] `PLATFORM_ADMIN_EMAILS` and `CONTACT_EMAIL` are set, so demo requests reach you
- [ ] Before a public launch, add a privacy policy and terms of service written for your company (not included)

## Environment variables

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `DATABASE_URL` | yes | SQLite (dev only) | PostgreSQL URL; `postgres://` is accepted |
| `SECRET_KEY` | yes (prod) | random in dev | ≥ 32 characters; signs SSO state |
| `BASE_URL` | yes (prod) | Render/Railway/Fly URL if detected | public `https://` URL |
| `ENVIRONMENT` | | `production` in the image | `production` enforces HTTPS and a real secret |
| `SIGNUP_MODE` | | `bootstrap` | `bootstrap`, `invite` or `open` |
| `SITE_NAME` | | `Enterprise Brain` | brand name across the site and emails |
| `CONTACT_EMAIL` | | | receives demo requests; shown for vulnerability reports |
| `PLATFORM_ADMIN_EMAILS` | | | comma-separated; can view demo requests |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_STARTTLS`, `MAIL_FROM` | recommended | | outgoing email |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | for SSO | | OpenID Connect provider |
| `OIDC_NAME`, `OIDC_ALLOWED_DOMAINS`, `OIDC_DEFAULT_ORG`, `OIDC_DEFAULT_ROLE` | | `SSO`, any, none, `member` | SSO behaviour |
| `SESSION_IDLE_HOURS`, `SESSION_MAX_DAYS` | | `12`, `7` | session lifetime |
| `OIDC_TRUST_IDP_MFA` | | `false` | `true` lets SSO sign-ins satisfy two-factor requirements (only if your IdP enforces MFA) |
| `ENCRYPTION_KEY` | | derived from `SECRET_KEY` | Fernet key that encrypts TOTP seeds at rest |
| `FORWARDED_ALLOW_IPS` | | `127.0.0.1` | proxies whose `X-Forwarded-For` is trusted (`*` only when the app is reachable solely through your proxy, as on Render and in `deploy/vps`) |
| `AUDIT_RETENTION_DAYS` | | `365` | audit events older than this are purged daily |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | | `5`, `5` | database connections per worker |
| `LOG_FORMAT` | | `json` in production | `json` or `text` |
| `MAINTENANCE` | | `on` | `off` disables the built-in daily housekeeping |
| `MAX_UPLOAD_MB` | | `10` | largest brain archive |
| `WEB_CONCURRENCY`, `PORT` | | `2`, `8000` | server workers and port |
| `DATA_DIR` | | `/data` | disposable cache of extracted brain snapshots |

## Security features (what you get)

* **Passwords:**
  * scrypt hashing, at least 12 characters, common passwords rejected
  * account lockout after 8 failures, plus per-network throttling
  * the same error whether an account exists or not
* **Two-factor:** TOTP with replay protection and 10 single-use recovery codes; can be enforced per organisation.
* **SSO:** OIDC authorization-code flow with PKCE, state and nonce, issuer and audience checks, and allowed domains.
* **Sessions:**
  * server-side, stored as hashes
  * `__Host-` cookies that are `Secure`, `HttpOnly` and `SameSite=Lax`
  * rotated after 2FA, with idle and absolute expiry
  * "sign out other sessions", and an automatic sign-out everywhere after a password reset
* **Web hardening:** CSRF tokens plus Origin checks on every form, a strict CSP with no inline scripts or styles, HSTS, `X-Frame-Options: DENY`, `no-store` caching on private pages.
* **API tokens:**
  * 256-bit random
  * stored only as SHA-256 hashes
  * scoped (`mcp`, `audit`, `publish`, `memory`), expiring, revocable
  * shown once
* **Multi-tenancy and auditability:**
  * every query is scoped to the organisation
  * roles are owner, admin, member and viewer
  * a security log records sign-ins, failures, lockouts, role changes, invites and tokens
* **Uploads:** brain archives are validated (only `.brain/`, no links, no `..`, bounded size) and compiled before they are accepted.

## Operating notes

* **Capacity.** One instance is enough for a small or mid-size user base: a single 2-worker container handled about 520 page requests/s and about 5,700 audit events/s in load tests. Grow vertically first (bigger instance, `WEB_CONCURRENCY`). The app is stateless, and rate limits, lockouts and sessions live in PostgreSQL, so a second instance later is a configuration change.
* **Schema changes.** These are versioned with Alembic. `brain-cloud serve` applies pending migrations (under a PostgreSQL lock) before serving, so every deploy upgrades safely.
* **Housekeeping and retention.** A daily job inside the app purges expired sessions, tokens and invites, plus audit events older than `AUDIT_RETENTION_DAYS`. Run it manually with `brain-cloud maintenance`.
* **Backups and restore.** See [Engineering and security](07-engineering-and-security.md#4-operating-one-production-instance).
* **Logs.** The app writes to stdout, so use your platform's log viewer. Hook failures and email errors are logged with context.
